"""Configuración de entorno compartida por backend, puente y tareas del líder."""

import os
from pathlib import Path

ENV_DEFECTO = Path(__file__).resolve().parent.parent / ".env"


def cargar_env(ruta: Path = ENV_DEFECTO) -> None:
    """Lee VARIABLE=valor y da prioridad a las variables del proceso."""
    if not ruta.exists():
        return
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        os.environ.setdefault(clave.strip(), valor.strip().strip('"'))
