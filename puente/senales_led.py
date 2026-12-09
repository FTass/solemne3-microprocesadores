"""Selecciona avisos del LED a partir de eventos recientes del clúster."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from puente.ordenes import FORMATO_ID, leer_fecha

PATRONES_SERIE = {"listo": 1, "cambio_lider": 2, "prueba": 3}


class SenalesLed:
    def __init__(self, equipo):
        self.equipo = equipo
        self.lider = None
        self.latido = None
        self.confirmacion = None
        self.cambio = None
        self.listo_enviado = False

    def observar(self, evento, datos, ahora):
        if evento == "lider":
            ts = leer_fecha(datos.get("ts"))
            lider = datos.get("lider")
            if not isinstance(lider, str) or not lider or not ts or not -2 <= (ahora - ts).total_seconds() < 15:
                return
            if self.latido and ts < self.latido:
                return
            if self.lider is not None and self.lider != lider:
                self.cambio = ahora + timedelta(seconds=30)
            self.lider, self.latido = lider, ts
        elif evento == "recibido":
            ts = leer_fecha(datos.get("ts"))
            if (ts and -2 <= (ahora - ts).total_seconds() < 10
                    and (self.confirmacion is None or ts > self.confirmacion)):
                self.confirmacion = ts

    def desconectar(self):
        self.listo_enviado = False
        self.confirmacion = None

    def siguiente(self, ahora):
        if self.latido is None or (ahora - self.latido).total_seconds() >= 15:
            return None
        if self.cambio:
            if ahora < self.cambio:
                return "cambio_lider"
            self.cambio = None
        if not self.listo_enviado and self.confirmacion and -2 <= (ahora - self.confirmacion).total_seconds() < 10:
            return "listo"
        return None

    def enviado(self, patron):
        if patron == "cambio_lider":
            self.cambio = None
        elif patron == "listo":
            self.listo_enviado = True

    def id_automatico(self):
        return f"{self.equipo}-led-{uuid4().hex[:8]}"


def validar_prueba(datos, ahora=None):
    ahora = ahora or datetime.now(timezone.utc)
    id_orden = datos.get("id")
    expira = leer_fecha(datos.get("expira"))
    if isinstance(id_orden, str) and FORMATO_ID.fullmatch(id_orden) and expira:
        if 0 < (expira - ahora).total_seconds() <= 30:
            return id_orden
    return None
