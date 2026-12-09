"""Descarga y validación del modelo publicado, y descarga del dataset.

Reglas:
- Un modelo solo se usa si su esquema es válido y su SHA-256 coincide con
  `model.sha256`.
- La actualización descarga a memoria, valida y recién entonces reemplaza los
  archivos locales. Si algo falla se conserva el último modelo válido.
- Las credenciales se leen de variables de entorno (HF_TOKEN); nunca del código.

Uso:
    python -m modelo.download modelo --url-base https://huggingface.co/<usuario>/<repo>/resolve/main
    python -m modelo.download dataset --repo <usuario>/<repo-dataset> --destino data/hf
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import tempfile
import urllib.request
from pathlib import Path

from modelo import features

VERSIONES_ESQUEMA = {"1.0"}
DIR_MODELO = Path(__file__).resolve().parent / "publicado"
ARCHIVO_MODELO = "model.json"
ARCHIVO_HASH = "model.sha256"
ARCHIVO_CACHE = "modelo_validado.json"

CAMPOS = {
    "schema_version": str,
    "model_version": int,
    "fecha_entrenamiento": str,
    "algoritmo": str,
    "variable_objetivo": str,
    "unidad": str,
    "horizonte_s": int,
    "horizonte_ventanas": int,
    "ventana_s": int,
    "min_lecturas_ventana": int,
    "intervalo_muestreo_s": (int, float),
    "tipo_objetivo": str,
    "variables_entrada": list,
    "ventanas_requeridas": int,
    "coeficientes": list,
    "intercepto": (int, float),
    "rango_valido": list,
    "antiguedad_maxima_s": (int, float),
    "metricas": dict,
}
METRICAS = ["mae_modelo", "mae_persistencia", "rmse_modelo", "rmse_persistencia"]


class ModeloInvalido(Exception):
    pass


def sha256_hex(contenido: bytes) -> str:
    return hashlib.sha256(contenido).hexdigest()


def texto_hash(contenido: bytes) -> str:
    """Formato compatible con `sha256sum -c`."""
    return f"{sha256_hex(contenido)}  {ARCHIVO_MODELO}\n"


def _finito(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def validar_modelo(contenido: bytes, hash_texto: str) -> dict:
    """Comprueba integridad y esquema. Devuelve el modelo o lanza ModeloInvalido."""
    partes = hash_texto.strip().split()
    if not partes or len(partes[0]) != 64:
        raise ModeloInvalido("Archivo de hash vacío o con formato incorrecto")
    if sha256_hex(contenido) != partes[0].lower():
        raise ModeloInvalido("El SHA-256 de model.json no coincide con model.sha256")
    try:
        m = json.loads(contenido.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ModeloInvalido(f"model.json no es JSON válido: {e}") from e
    if not isinstance(m, dict):
        raise ModeloInvalido("model.json debe ser un objeto")
    for campo, tipo in CAMPOS.items():
        if campo not in m:
            raise ModeloInvalido(f"Falta el campo '{campo}'")
        if not isinstance(m[campo], tipo) or isinstance(m[campo], bool):
            raise ModeloInvalido(f"Tipo incorrecto en '{campo}'")
    if m["schema_version"] not in VERSIONES_ESQUEMA:
        raise ModeloInvalido(f"Versión de esquema no soportada: {m['schema_version']}")
    if m["tipo_objetivo"] != "cambio":
        raise ModeloInvalido("tipo_objetivo no soportado")
    vars_ = m["variables_entrada"]
    if not vars_ or any(not isinstance(v, str) or v not in features.DEFINICIONES for v in vars_):
        raise ModeloInvalido("variables_entrada vacías o desconocidas")
    if len(m["coeficientes"]) != len(vars_):
        raise ModeloInvalido("La cantidad de coeficientes no coincide con las variables de entrada")
    if not all(_finito(c) for c in m["coeficientes"]) or not _finito(m["intercepto"]):
        raise ModeloInvalido("Coeficientes o intercepto no numéricos o no finitos")
    if m["model_version"] < 1 or m["ventana_s"] <= 0 or m["horizonte_ventanas"] <= 0:
        raise ModeloInvalido("Versión, ventana u horizonte no válidos")
    if m["horizonte_ventanas"] * m["ventana_s"] != m["horizonte_s"]:
        raise ModeloInvalido("horizonte_s no es coherente con ventana_s y horizonte_ventanas")
    if m["ventanas_requeridas"] < max(features.VENTANAS_REQUERIDAS[v] for v in vars_):
        raise ModeloInvalido("ventanas_requeridas es menor que lo que exigen las variables")
    rango = m["rango_valido"]
    if len(rango) != 2 or not all(_finito(x) for x in rango) or rango[0] >= rango[1]:
        raise ModeloInvalido("rango_valido incorrecto")
    if m["min_lecturas_ventana"] <= 0:
        raise ModeloInvalido("La ventana necesita al menos una lectura")
    if not _finito(m["antiguedad_maxima_s"]) or m["antiguedad_maxima_s"] <= 0:
        raise ModeloInvalido("La antigüedad máxima debe ser positiva")
    met = m["metricas"]
    if not all(_finito(met.get(k)) for k in METRICAS):
        raise ModeloInvalido("Faltan métricas o no son numéricas")
    # Un modelo publicado debe haber superado la compuerta.
    if not met["mae_modelo"] < met["mae_persistencia"]:
        raise ModeloInvalido("El modelo no supera a la persistencia (MAE)")
    return m


def cargar_modelo(directorio: str | Path = DIR_MODELO) -> dict:
    """Lee y valida el modelo local. Lanza ModeloInvalido si no existe o no es válido."""
    d = Path(directorio)
    try:
        cache = d / ARCHIVO_CACHE
        if cache.is_file():
            paquete = json.loads(cache.read_text(encoding="utf-8"))
            return validar_modelo(paquete["contenido"].encode("utf-8"), paquete["hash"])
        contenido = (d / ARCHIVO_MODELO).read_bytes()
        hash_texto = (d / ARCHIVO_HASH).read_text(encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise ModeloInvalido(f"No existe un modelo aprobado en {d}") from e
    return validar_modelo(contenido, hash_texto)


def _escribir_atomico(ruta: Path, contenido: bytes) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=ruta.parent, prefix=".tmp_")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(contenido)
        os.replace(tmp, ruta)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def instalar_modelo(contenido: bytes, hash_texto: str, directorio: str | Path = DIR_MODELO) -> dict:
    """Valida y, solo si es válido, reemplaza el modelo local."""
    m = validar_modelo(contenido, hash_texto)
    d = Path(directorio)
    _escribir_atomico(d / ARCHIVO_MODELO, contenido)
    _escribir_atomico(d / ARCHIVO_HASH, hash_texto.encode("utf-8"))
    return m


def _descargar(url: str, token: str | None, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "solemne3-modelo"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def actualizar_modelo(
    url_base: str,
    directorio: str | Path = DIR_MODELO,
    token: str | None = None,
    timeout: float = 30.0,
    descargar=_descargar,
    *,
    cache_atomica: bool = False,
    modelo_base: dict | None = None,
) -> dict:
    """Descarga model.json y model.sha256 desde `url_base` y los instala si son válidos.

    Nunca lanza excepciones por fallos de red o validación: devuelve un resumen
    e indica qué modelo queda vigente.
    """
    try:
        anterior = cargar_modelo(directorio)
    except ModeloInvalido:
        anterior = None
    if modelo_base and (anterior is None or modelo_base["model_version"] > anterior["model_version"]):
        anterior = modelo_base
    vigente = anterior["model_version"] if anterior else None
    base = url_base.rstrip("/")
    try:
        contenido = descargar(f"{base}/{ARCHIVO_MODELO}", token, timeout)
        hash_texto = descargar(f"{base}/{ARCHIVO_HASH}", token, timeout).decode("utf-8")
        m = validar_modelo(contenido, hash_texto)
        if anterior:
            if m["model_version"] < vigente:
                raise ModeloInvalido("La versión remota es anterior a la vigente")
            if any(m[k] != anterior[k] for k in ("variable_objetivo", "horizonte_s", "unidad")):
                raise ModeloInvalido("La predicción remota no coincide con la variable, horizonte o unidad vigentes")
            if m["model_version"] == vigente:
                return {"actualizado": True, "modelo_vigente": vigente, "anterior": vigente}
        if cache_atomica:
            paquete = {"contenido": contenido.decode("utf-8"), "hash": hash_texto}
            _escribir_atomico(Path(directorio) / ARCHIVO_CACHE, json.dumps(paquete).encode("utf-8"))
        else:
            instalar_modelo(contenido, hash_texto, directorio)
    except (OSError, ModeloInvalido, UnicodeDecodeError) as e:
        return {
            "actualizado": False,
            "motivo": f"{type(e).__name__}: {e}",
            "modelo_vigente": vigente,
            "mensaje": "Se conserva el último modelo válido" if vigente else "El sistema no dispone de un modelo aprobado",
        }
    return {"actualizado": True, "modelo_vigente": m["model_version"], "anterior": vigente}


def url_base_hf(repo_id: str, revision: str = "main") -> str:
    """URL base de un repositorio de modelo en Hugging Face."""
    return f"https://huggingface.co/{repo_id}/resolve/{revision}"


def descargar_dataset(repo_id: str, destino: str | Path, token: str | None = None) -> list[Path]:
    """Descarga los CSV de un dataset de Hugging Face y devuelve sus rutas ordenadas."""
    from huggingface_hub import snapshot_download

    ruta = snapshot_download(
        repo_id=repo_id,
        repo_type="dataset",
        local_dir=str(destino),
        allow_patterns=["*.csv", "**/*.csv"],
        token=token,
    )
    archivos = sorted(Path(ruta).rglob("*.csv"))
    if not archivos:
        raise FileNotFoundError(f"El dataset {repo_id} no contiene archivos CSV")
    return archivos


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    pm = sub.add_parser("modelo", help="Descargar y validar el modelo aprobado")
    pm.add_argument("--url-base", default=os.environ.get("MODELO_URL_BASE"))
    pm.add_argument("--repo-hf", default=os.environ.get("HF_MODEL_REPO"), help="Alternativa a --url-base")
    pm.add_argument("--destino", default=str(DIR_MODELO))
    pd_ = sub.add_parser("dataset", help="Descargar el dataset desde Hugging Face")
    pd_.add_argument("--repo", default=os.environ.get("HF_DATASET_REPO"))
    pd_.add_argument("--destino", default="data/hf")
    a = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    token = os.environ.get("HF_TOKEN") or None

    if a.cmd == "modelo":
        url = a.url_base or (url_base_hf(a.repo_hf) if a.repo_hf else None)
        if not url:
            print("Configure --url-base / MODELO_URL_BASE o --repo-hf / HF_MODEL_REPO", file=sys.stderr)
            return 2
        r = actualizar_modelo(url, a.destino, token)
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r["actualizado"] else 1
    if not a.repo:
        print("Configure --repo o HF_DATASET_REPO", file=sys.stderr)
        return 2
    for f in descargar_dataset(a.repo, a.destino, token):
        print(f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
