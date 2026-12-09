"""Validación de las órdenes para el actuador y su traducción al formato serie.

Toda orden que llega por MQTT se valida aquí antes de llegar al Arduino. Lo que se rechaza
queda en el log con el motivo.

Formato serie que asume el puente (para el firmware del nodo con LED), una línea JSON por mensaje:

  PC → Arduino, orden ya validada:
      {"id":"eq07-20261201T1016","accion":"encender","duracion_s":120,"ttl_s":284}
      ttl_s son los segundos que le quedan a la orden antes de vencer, porque el Arduino no tiene reloj.
      El Arduino la descarta si ttl_s <= 0 o si el id es igual al de la última orden que aplicó.

  PC → Arduino, latido cada 20 s mientras el puente está conectado al broker:
      {"latido":1}
      Si en 60 s no llega una orden válida ni un latido, el Arduino apaga el LED (modo seguro).

  Arduino → PC, estado del LED: al arrancar, cada vez que cambia y en respuesta a cada latido:
      {"led":"encendido","id":"eq07-20261201T1016","restante_s":120}
      {"led":"apagado","id":"eq07-20261201T1016","restante_s":0}
      {"led":"apagado","id":"modo_seguro","restante_s":0}
      El puente lo publica retenido en micro/eq07/actuador/led/estado.

  Arduino → PC, telemetría cada 2 s, en JSON con las claves de config.toml:
      {"temp_C":23.4,"hum_pct":51.8}
      El Arduino A todavía manda CSV (temperatura,humedad,lux,distancia,bpm,movimiento); el puente acepta los dos.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

CAMPOS = ("id", "actuador", "accion", "duracion_s", "origen", "motivo", "expira")
FORMATO_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,40}$")  # corto y sin comillas, porque viaja tal cual al Arduino


class ValidadorOrdenes:
    def __init__(self, actuador: str, acciones, origenes, duracion_s, vigencia_max_s: int):
        self.actuador = actuador
        self.acciones = set(acciones)
        self.origenes = set(origenes)
        self.duracion_min, self.duracion_max = duracion_s
        self.vigencia_max_s = vigencia_max_s

    def validar(self, texto: str, ahora: datetime | None = None) -> tuple[dict | None, str]:
        """Devuelve (orden, "ok") o (None, motivo). El id repetido lo revisa el puente con la cola local."""
        ahora = ahora or datetime.now(timezone.utc)
        try:
            orden = json.loads(texto)
        except ValueError:
            return None, "json_invalido"
        if not isinstance(orden, dict):
            return None, "no_es_objeto"
        for campo in CAMPOS:
            if campo not in orden:
                return None, f"falta_{campo}"

        if not isinstance(orden["id"], str) or not FORMATO_ID.fullmatch(orden["id"]):
            return None, "id_invalido"
        if orden["actuador"] != self.actuador:
            return None, "actuador_incorrecto"
        if not isinstance(orden["accion"], str) or orden["accion"] not in self.acciones:
            return None, "accion_no_permitida"
        if not isinstance(orden["origen"], str) or orden["origen"] not in self.origenes:
            return None, "origen_no_permitido"
        duracion = orden["duracion_s"]
        if type(duracion) is not int:
            return None, "duracion_invalida"
        if not self.duracion_min <= duracion <= self.duracion_max:
            return None, "duracion_fuera_de_rango"
        if not isinstance(orden["motivo"], str):
            return None, "motivo_invalido"

        expira = leer_fecha(orden["expira"])
        if expira is None:
            return None, "expira_invalido"
        restante = (expira - ahora).total_seconds()
        if restante <= 0:
            return None, "vencida"
        if restante > self.vigencia_max_s:
            return None, "vence_demasiado_lejos"
        return orden, "ok"

    @staticmethod
    def linea_serie(orden: dict, ahora: datetime | None = None) -> str:
        """Orden compacta para el Arduino: TTL relativo en vez de la fecha de vencimiento."""
        ahora = ahora or datetime.now(timezone.utc)
        ttl = int((leer_fecha(orden["expira"]) - ahora).total_seconds())
        compacta = {"id": orden["id"], "accion": orden["accion"], "duracion_s": int(orden["duracion_s"]), "ttl_s": ttl}
        return json.dumps(compacta, separators=(",", ":"))


def leer_fecha(texto) -> datetime | None:
    """'2026-12-01T10:21:00Z' → datetime en UTC; None si no es ISO 8601 con zona horaria."""
    if not isinstance(texto, str):
        return None
    try:
        fecha = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return None
    if fecha.tzinfo is None:
        return None  # sin zona horaria no se puede comparar con seguridad
    return fecha.astimezone(timezone.utc)
