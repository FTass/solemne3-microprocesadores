"""Ciclo principal del agente autónomo basado en reglas (sin LLM).

Flujo de cada ejecución:
  1. Sincroniza elementos pendientes acumulados durante desconexiones previas.
  2. Carga `politicas.json` y `memoria.jsonl` desde Google Drive (o caché local).
  3. Carga lecturas recientes (Hugging Face o CSV local) y obtiene predicción con `model.json`.
  4. Evalúa decisiones pasadas en `memoria.jsonl` para registrar aciertos y errores.
  5. Proyecta la tendencia de `temp_C` y decide con reglas deterministas y guardarraíles.
  6. Emite alerta (con notificación opcional por Telegram) respetando límite horario.
  7. Genera `decision.json` e informe con ID determinista en `informes/` y sincroniza
     hacia Google Drive (o guarda en caché local si no hay Internet).

Uso:
    python -m agente.agente --datos "data/*.csv" --usar-ultimo-ts --solo-local
    python -m agente.agente --fuente huggingface
"""

from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import pandas as pd

from agente.drive_client import (
    DIR_CACHE_DEFECTO,
    AlmacenAgente,
    crear_cliente_desde_entorno,
)
from agente.informes import enviar_alerta_telegram, generar_informe_markdown
from agente.memoria import (
    asegurar_utc,
    combinar_memoria,
    evaluar_memoria,
    iso_utc,
    parsear_iso,
    resumen_aciertos,
)
from agente.reglas import decidir
from modelo.download import (
    DIR_MODELO, ModeloInvalido, actualizar_modelo, cargar_modelo, descargar_dataset, url_base_hf,
)
from modelo.predict import predecir

log = logging.getLogger("agente")
DIR_SALIDA_DEFECTO = Path(__file__).resolve().parent / "salida"


def resolver_archivos_csv(patrones: list[str] | str) -> list[Path]:
    """Expande uno o más patrones glob/rutas a una lista ordenada de archivos CSV."""
    lista = [patrones] if isinstance(patrones, str) else list(patrones)
    encontrados: set[Path] = set()
    for patron in lista:
        matches = glob.glob(patron, recursive=True)
        if matches:
            for m in matches:
                p = Path(m)
                if p.is_file() and p.suffix.lower() == ".csv":
                    encontrados.add(p)
        else:
            p = Path(patron)
            if p.is_dir():
                encontrados.update(p.rglob("*.csv"))
            elif p.is_file():
                encontrados.add(p)
    return sorted(encontrados)


def cargar_lecturas_csv(archivos: list[Path]) -> pd.DataFrame:
    """Carga y combina uno o más CSV de lecturas ordenados sin timestamps duplicados."""
    if not archivos:
        return pd.DataFrame()
    marcos = []
    for ruta in archivos:
        df = pd.read_csv(ruta)
        if not df.empty and "timestamp" in df.columns:
            marcos.append(df)
    if not marcos:
        return pd.DataFrame()
    combinado = pd.concat(marcos, ignore_index=True)
    combinado["timestamp"] = pd.to_datetime(combinado["timestamp"], errors="coerce")
    combinado = combinado.dropna(subset=["timestamp"])
    combinado = combinado.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    return combinado


def _ahora_desde_ultimo_ts(df: pd.DataFrame) -> datetime:
    if df.empty or "timestamp" not in df.columns:
        return datetime.now(timezone.utc)
    ts_max = pd.to_datetime(df["timestamp"], errors="coerce").dropna().max()
    if pd.isna(ts_max):
        return datetime.now(timezone.utc)
    redondeado = ts_max.ceil("20s")
    dt = redondeado.to_pydatetime()
    return asegurar_utc(dt)


def ejecutar_ciclo(
    lecturas_df: pd.DataFrame,
    almacen: AlmacenAgente,
    ahora: datetime | None = None,
    directorio_modelo: str | Path = DIR_MODELO,
    equipo_override: str | None = None,
    enviar_telegram_fn: Callable[[str], dict] = enviar_alerta_telegram,
    salida_dir: str | Path | None = None,
    modelo: dict | None = None,
) -> dict:
    """Ejecuta un ciclo completo del agente y devuelve un resumen estructurado."""
    ahora_utc = asegurar_utc(ahora) if ahora is not None else datetime.now(timezone.utc)
    # `modelo.predict` trabaja con timestamps locales/naive del dataset
    ahora_modelo = ahora_utc.replace(tzinfo=None)

    sync_prev = almacen.sincronizar_pendientes()
    politicas, origen_politicas = almacen.cargar_politicas()
    memoria_prev, origen_memoria = almacen.cargar_memoria()

    prediccion = predecir(lecturas_df, modelo=modelo, ahora=ahora_modelo, directorio_modelo=directorio_modelo)

    memoria_eval, entradas_evaluadas = evaluar_memoria(
        memoria_prev, lecturas_df, politicas, ahora_utc
    )

    resultado = decidir(
        prediccion=prediccion,
        lecturas_df=lecturas_df,
        politicas=politicas,
        memoria=memoria_eval,
        ahora=ahora_utc,
        equipo_override=equipo_override,
    )

    memoria_nueva = combinar_memoria(memoria_eval, [resultado["registro_memoria"]])
    entradas_delta = combinar_memoria(entradas_evaluadas, [resultado["registro_memoria"]])
    resumen_mem = resumen_aciertos(memoria_nueva)

    estado_telegram = None
    if resultado["alerta"]["emitir"]:
        estado_telegram = enviar_telegram_fn(resultado["alerta"]["mensaje"])

    # Primero estimamos offline si no hay cliente remoto; si falla el push remoto,
    # la copia en caché refleja exactamente la decisión y se sincronizará al volver red.
    offline_estimado = almacen.remoto is None
    informe_id, nombre_informe, contenido_informe = generar_informe_markdown(
        resultado=resultado,
        politicas=politicas,
        resumen_memoria=resumen_mem,
        ahora=ahora_utc,
        estado_telegram=estado_telegram,
        modo_offline=offline_estimado,
    )

    estado_guardado = almacen.guardar_ciclo(
        decision=resultado["decision_json"],
        memoria_completa=memoria_nueva,
        entradas_memoria_delta=entradas_delta,
        nombre_informe=nombre_informe,
        contenido_informe=contenido_informe,
    )

    salida = {
        "timestamp": iso_utc(ahora_utc),
        "equipo": resultado["decision_json"]["equipo"],
        "modo_operacion": "reglas",
        "origen_politicas": origen_politicas,
        "origen_memoria": origen_memoria,
        "sync_pendientes_previos": sync_prev,
        "guardado_drive": estado_guardado,
        "evaluaciones_nuevas": len(entradas_evaluadas),
        "resumen_memoria": resumen_mem,
        "decision": resultado["decision_json"],
        "alerta": resultado["alerta"],
        "telegram": estado_telegram,
        "informe": {
            "id": informe_id,
            "archivo": nombre_informe,
        },
    }

    if salida_dir is not None:
        out_path = Path(salida_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        (out_path / "ultimo_ciclo.json").write_text(
            json.dumps(salida, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (out_path / nombre_informe).write_text(contenido_informe, encoding="utf-8")

    return salida


def crear_ciclo_sqlite(db, almacen, es_lider, equipo=None):
    """Prepara el ciclo recurrente del líder con muestras de n1 y el modelo validado."""
    modo_simulado = os.environ.get("EQ07_SIMULACION") == "1"
    cache_modelo = almacen.cache_dir / "modelo"
    url_modelo = os.environ.get("MODELO_URL_BASE")
    if not url_modelo and os.environ.get("HF_MODEL_REPO"):
        url_modelo = url_base_hf(os.environ["HF_MODEL_REPO"])
    try:
        modelo_base = cargar_modelo(DIR_MODELO)
    except ModeloInvalido as exc:
        log.warning("%s", exc)
        modelo_base = None
    proxima_revision = 0.0
    ultimo_minuto = None

    def evaluar():
        nonlocal proxima_revision, ultimo_minuto
        minuto = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        if minuto == ultimo_minuto:
            return False
        if url_modelo and not modo_simulado and time.monotonic() >= proxima_revision:
            proxima_revision = time.monotonic() + 600
            resultado = actualizar_modelo(
                url_modelo, cache_modelo, os.environ.get("HF_TOKEN"), timeout=5,
                cache_atomica=True, modelo_base=modelo_base,
            )
            log.info("Actualización de modelo %s", resultado)
        if not es_lider():
            return False
        try:
            modelo = cargar_modelo(cache_modelo)
        except ModeloInvalido:
            modelo = modelo_base
        if modelo_base and modelo["model_version"] < modelo_base["model_version"]:
            modelo = modelo_base
        ahora = datetime.now(timezone.utc)
        filas = db.lecturas_desde(ahora - timedelta(minutes=15), simulado=modo_simulado)
        lecturas = pd.DataFrame(filas)
        if not lecturas.empty:
            lecturas["timestamp"] = pd.to_datetime(lecturas["timestamp"], utc=True).dt.tz_localize(None)
        res = ejecutar_ciclo(
            lecturas, almacen, ahora=ahora, equipo_override=equipo, modelo=modelo,
            salida_dir=almacen.cache_dir if modo_simulado else DIR_SALIDA_DEFECTO,
            enviar_telegram_fn=(lambda _: {"enviado": False, "motivo": "simulacion"}) if modo_simulado else enviar_alerta_telegram,
        )
        ultimo_minuto = ahora.replace(second=0, microsecond=0)
        log.info("Ciclo %s, predicción %s", res["decision"]["id"], res["decision"]["prediccion"])
        return True

    return evaluar


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Ejecuta un ciclo del agente IoT basado en reglas deterministas (sin LLM)."
    )
    parser.add_argument(
        "--fuente",
        choices=["local", "huggingface"],
        default="local",
        help="Origen de las lecturas (por defecto: local).",
    )
    parser.add_argument(
        "--datos",
        default="data/*.csv",
        help="Patrón o ruta de CSV cuando --fuente=local (por defecto: data/*.csv).",
    )
    parser.add_argument(
        "--repo-hf",
        default=os.environ.get("HF_DATASET_REPO"),
        help="Repositorio de dataset en Hugging Face (o variable HF_DATASET_REPO).",
    )
    parser.add_argument(
        "--destino-hf",
        default="data/hf",
        help="Carpeta temporal donde descargar CSV desde Hugging Face.",
    )
    parser.add_argument(
        "--modelo",
        default=str(DIR_MODELO),
        help="Directorio con model.json y model.sha256.",
    )
    parser.add_argument(
        "--cache-dir",
        default=str(DIR_CACHE_DEFECTO),
        help="Directorio de caché local y cola offline.",
    )
    parser.add_argument(
        "--salida-dir",
        default=str(DIR_SALIDA_DEFECTO),
        help="Directorio donde escribir el resumen local del ciclo.",
    )
    parser.add_argument(
        "--equipo",
        default=os.environ.get("EQUIPO_ID"),
        help="Identificador del equipo (ej. eq01). Si se omite, se toma de politicas.json.",
    )
    parser.add_argument(
        "--ahora",
        help="Timestamp ISO-8601 de referencia para reproducibilidad/pruebas.",
    )
    parser.add_argument(
        "--usar-ultimo-ts",
        action="store_true",
        help="Usa el último timestamp del CSV como hora de referencia (útil con datos históricos).",
    )
    parser.add_argument(
        "--solo-local",
        action="store_true",
        help="No intenta conectar a Google Drive (opera en modo offline/local).",
    )
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.fuente == "huggingface":
        if not args.repo_hf:
            print("Configure --repo-hf o HF_DATASET_REPO para usar --fuente huggingface", file=sys.stderr)
            return 2
        token_hf = os.environ.get("HF_TOKEN") or None
        try:
            archivos = descargar_dataset(args.repo_hf, args.destino_hf, token=token_hf)
        except Exception as exc:
            log.warning("No se pudo descargar desde Hugging Face (%s); se intenta caché local.", exc)
            archivos = resolver_archivos_csv(args.destino_hf)
    else:
        archivos = resolver_archivos_csv(args.datos)

    lecturas_df = cargar_lecturas_csv(archivos)

    if args.ahora:
        ahora = parsear_iso(args.ahora)
        if ahora is None:
            print(f"Timestamp --ahora inválido: {args.ahora}", file=sys.stderr)
            return 2
    elif args.usar_ultimo_ts:
        ahora = _ahora_desde_ultimo_ts(lecturas_df)
    else:
        ahora = datetime.now(timezone.utc)

    cliente = None if args.solo_local else crear_cliente_desde_entorno()
    almacen = AlmacenAgente(cliente_remoto=cliente, cache_dir=args.cache_dir)

    res = ejecutar_ciclo(
        lecturas_df=lecturas_df,
        almacen=almacen,
        ahora=ahora,
        directorio_modelo=args.modelo,
        equipo_override=args.equipo,
        salida_dir=args.salida_dir,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
