"""Exportación periódica de lecturas hacia un dataset de Hugging Face.

Solo la máquina líder exporta. Cada ejecución sube un CSV con las lecturas
nuevas desde la última exportación confirmada; el estado se actualiza solo
después de una subida exitosa, por lo que un fallo se reintenta en el ciclo
siguiente sin perder datos.

Interfaces disponibles:
- FuenteLecturas: `FuenteSQLite` usa la base SQLite del backend; `FuenteCSV` sirve para pruebas.
- es_lider: usa el estado persistido por el proceso líder o el fallback `PUENTE_ES_LIDER=1`.

Uso (desarrollo, sin publicar nada):
    python -m puente.export_dataset --fuente-csv data/ejemplo.csv --destino-local salida_export --una-vez
Uso (SQLite del backend):
    python -m puente.export_dataset --db backend/datos/backend.sqlite --destino-local salida_export --una-vez
Uso (Hugging Face, requiere HF_TOKEN y HF_DATASET_REPO en el entorno):
    python -m puente.export_dataset --fuente-csv ... --intervalo 600
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Protocol

import pandas as pd

from backend.database import BaseDatos
from modelo.features import COLUMNAS
from puente.lider import crear_verificador_lider
from puente.configuracion import cargar_env

log = logging.getLogger("export_dataset")
FORMATO_TS = "%Y-%m-%dT%H:%M:%S"
INTERVALO_S = 600


class FuenteLecturas(Protocol):
    def lecturas_desde(self, desde: datetime | None) -> list[dict]:
        """Lecturas con timestamp estrictamente posterior a `desde` (todas si es None)."""


class Destino(Protocol):
    def subir(self, ruta_local: Path, ruta_destino: str) -> None:
        """Sube el archivo; debe lanzar una excepción si falla."""


class FuenteCSV:
    """Fuente de lecturas basada en un CSV (para desarrollo y pruebas)."""

    def __init__(self, ruta: str | Path):
        self.ruta = Path(ruta)

    def lecturas_desde(self, desde: datetime | None) -> list[dict]:
        df = pd.read_csv(self.ruta)
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
        if desde is not None:
            df = df[df["timestamp"] > pd.Timestamp(desde)]
        return df.to_dict("records")


class FuenteSQLite:
    """Fuente de lecturas respaldada por la base SQLite del backend."""

    def __init__(self, ruta: str | Path):
        self.db = BaseDatos(ruta)

    def lecturas_desde(self, desde: datetime | None) -> list[dict]:
        return self.db.lecturas_desde(desde)

    def lecturas_despues_de_id(self, cursor: int) -> list[dict]:
        return self.db.lecturas_desde(None, despues_id=cursor)


def lider_por_entorno() -> bool:
    """Provisional: hasta que exista la elección de líder."""
    return os.environ.get("PUENTE_ES_LIDER", "0") == "1"


class DestinoLocal:
    """Copia los archivos a un directorio local (modo de prueba, no publica)."""

    def __init__(self, directorio: str | Path):
        self.directorio = Path(directorio)

    def subir(self, ruta_local: Path, ruta_destino: str) -> None:
        final = self.directorio / ruta_destino
        final.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ruta_local, final)


class DestinoHF:
    """Sube archivos a un repositorio de tipo dataset en Hugging Face."""

    def __init__(self, repo_id: str, token: str):
        from huggingface_hub import HfApi

        self.repo_id = repo_id
        self.api = HfApi(token=token)

    def subir(self, ruta_local: Path, ruta_destino: str) -> None:
        self.api.upload_file(
            path_or_fileobj=str(ruta_local),
            path_in_repo=ruta_destino,
            repo_id=self.repo_id,
            repo_type="dataset",
            commit_message=f"Exportación de lecturas {Path(ruta_destino).name}",
        )


def _leer_estado(ruta: Path) -> datetime | None:
    if not ruta.exists():
        return None
    valor = json.loads(ruta.read_text(encoding="utf-8")).get("ultimo_timestamp")
    return pd.Timestamp(valor).to_pydatetime() if valor else None


def _guardar_estado(ruta: Path, ultimo: datetime, cursor: int | None = None) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_suffix(".tmp")
    estado = {"ultimo_timestamp": ultimo.strftime(FORMATO_TS)}
    if cursor is not None:
        estado["ultimo_id"] = cursor
    tmp.write_text(json.dumps(estado), encoding="utf-8")
    os.replace(tmp, ruta)


def preparar_lote(lecturas: list[dict], desde: datetime | None) -> pd.DataFrame:
    """Valida columnas, descarta timestamps inválidos o repetidos y ordena."""
    df = pd.DataFrame(lecturas)
    faltantes = [c for c in COLUMNAS if c not in df.columns]
    if faltantes:
        raise ValueError(f"Faltan columnas en las lecturas: {faltantes}")
    df = df[COLUMNAS].copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], format="mixed", utc=True, errors="coerce").dt.tz_localize(None)
    df = df.dropna(subset=["timestamp"])
    if desde is not None:
        df = df[df["timestamp"] > pd.Timestamp(desde)]
    return df.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)


def nombre_lote(df: pd.DataFrame) -> str:
    ini, fin = df["timestamp"].iloc[0], df["timestamp"].iloc[-1]
    return f"lecturas/{ini:%Y/%m/%d}/lecturas_{ini:%Y%m%dT%H%M%S}_{fin:%Y%m%dT%H%M%S}.csv"


def exportar_una_vez(
    fuente: FuenteLecturas,
    es_lider: Callable[[], bool],
    destino: Destino,
    ruta_estado: str | Path,
) -> dict:
    if not es_lider():
        return {"exportado": False, "motivo": "no_es_lider"}
    ruta_estado = Path(ruta_estado)
    desde, cursor = None, None
    if isinstance(fuente, FuenteSQLite):
        # El orden de inserción incluye lecturas antiguas que llegaron tras recuperar MQTT.
        estado = json.loads(ruta_estado.read_text(encoding="utf-8")) if ruta_estado.exists() else {}
        lecturas = fuente.lecturas_despues_de_id(estado.get("ultimo_id", 0))
        if lecturas:
            cursor = max(lectura["id"] for lectura in lecturas)
    else:
        desde = _leer_estado(ruta_estado)
        lecturas = fuente.lecturas_desde(desde)
    df = preparar_lote(lecturas, desde) if len(lecturas) else pd.DataFrame()
    if df.empty:
        return {"exportado": False, "motivo": "sin_lecturas_nuevas", "desde": str(desde)}
    ruta_destino = nombre_lote(df)
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / Path(ruta_destino).name
        df.to_csv(local, index=False, date_format=FORMATO_TS)
        if cursor is not None:
            huella = hashlib.sha256(local.read_bytes()).hexdigest()[:12]
            ruta_destino = f"{ruta_destino.removesuffix('.csv')}_{huella}.csv"
        if not es_lider():
            return {"exportado": False, "motivo": "no_es_lider"}
        destino.subir(local, ruta_destino)  # si falla, el estado no avanza
    ultimo = df["timestamp"].iloc[-1].to_pydatetime()
    _guardar_estado(ruta_estado, ultimo, cursor)
    return {"exportado": True, "archivo": ruta_destino, "lecturas": int(len(df)), "hasta": ultimo.strftime(FORMATO_TS)}


def ejecutar_periodicamente(fuente, es_lider, destino, ruta_estado, intervalo_s: int = INTERVALO_S) -> None:
    while True:
        inicio = time.monotonic()
        try:
            log.info(json.dumps(exportar_una_vez(fuente, es_lider, destino, ruta_estado), ensure_ascii=False))
        except Exception:  # se registra y se reintenta en el siguiente ciclo
            log.exception("Fallo en la exportación; se reintentará")
        time.sleep(max(0.0, intervalo_s - (time.monotonic() - inicio)))


def main(argv: list[str] | None = None) -> int:
    cargar_env()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    fuente = p.add_mutually_exclusive_group(required=True)
    fuente.add_argument("--fuente-csv", help="Lee lecturas desde un CSV")
    fuente.add_argument("--db", nargs="?", const=os.environ.get("BACKEND_DB") or "backend/datos/backend.sqlite",
                        help="Lee SQLite (por defecto usa BACKEND_DB)")
    p.add_argument("--destino-local", help="Escribe en este directorio en vez de Hugging Face")
    p.add_argument("--estado", default="puente/estado_exportacion.json")
    p.add_argument("--estado-lider", help="Ruta al estado_lider.json mantenido por puente.lider")
    p.add_argument("--intervalo", type=int, default=INTERVALO_S)
    p.add_argument("--una-vez", action="store_true")
    p.add_argument("--forzar-lider", action="store_true", help="Solo para pruebas locales")
    a = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if a.destino_local:
        destino = DestinoLocal(a.destino_local)
    else:
        repo, token = os.environ.get("HF_DATASET_REPO"), os.environ.get("HF_TOKEN")
        if not repo or not token:
            print("Configure HF_DATASET_REPO y HF_TOKEN, o use --destino-local", file=sys.stderr)
            return 2
        destino = DestinoHF(repo, token)
    es_lider = (lambda: True) if a.forzar_lider else crear_verificador_lider(a.estado_lider)
    if a.db:
        fuente = FuenteSQLite(a.db)
    else:
        fuente = FuenteCSV(a.fuente_csv)
    if a.una_vez:
        print(json.dumps(exportar_una_vez(fuente, es_lider, destino, a.estado), ensure_ascii=False))
        return 0
    ejecutar_periodicamente(fuente, es_lider, destino, a.estado, a.intervalo)
    return 0


if __name__ == "__main__":
    sys.exit(main())
