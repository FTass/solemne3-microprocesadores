from __future__ import annotations

import json
import logging
import math
import os
import threading
from collections.abc import Callable
from pathlib import Path

import paho.mqtt.client as mqtt

from backend.database import BaseDatos

log = logging.getLogger("backend.mqtt")

RANGOS = {
    "temp_C": (0, 50),
    "hum_pct": (20, 90),
    "luz_lux": (0, 65535),
    "dist_cm": (2, 400),
    "bpm": (0, 240),
    "movimiento": (0, 1),
}


def cargar_env(ruta: Path) -> None:
    if not ruta.exists():
        return
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        os.environ.setdefault(clave.strip(), valor.strip().strip('"'))


class ClienteMQTT:
    def __init__(
        self,
        db: BaseDatos,
        equipo: str | None = None,
        on_event: Callable[[dict], None] | None = None,
    ):
        cargar_env(Path(__file__).resolve().parent.parent / ".env")
        self.db = db
        self.equipo = equipo or os.environ.get("EQUIPO_ID", "eq07")
        self.on_event = on_event
        self.host = os.environ.get("MQTT_BROKER_HOST", "localhost")
        self.port = int(os.environ.get("MQTT_BROKER_PORT", "8883"))
        self.username = os.environ.get("MQTT_USERNAME") or "backend"
        self.password = os.environ.get("MQTT_PASSWORD") or os.environ.get("MQTT_PASS_BACKEND")
        ca = os.environ.get("MQTT_CA_CERT")
        self.ca = str(Path(ca)) if ca else None
        self.conectado = threading.Event()
        self.cliente = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"backend-{self.equipo}",
            clean_session=False,
        )
        if self.username:
            self.cliente.username_pw_set(self.username, self.password or "")
        if self.ca:
            ca_ruta = Path(self.ca)
            if ca_ruta.exists():
                self.cliente.tls_set(ca_certs=str(ca_ruta))
        self.cliente.reconnect_delay_set(min_delay=1, max_delay=10)
        self.cliente.on_connect = self._al_conectar
        self.cliente.on_disconnect = self._al_desconectar
        self.cliente.on_subscribe = self._al_suscribir
        self.cliente.on_message = self._al_recibir

    def iniciar(self) -> None:
        self.cliente.connect_async(self.host, self.port, keepalive=15)
        self.cliente.loop_start()

    def detener(self) -> None:
        if self.conectado.is_set():
            self.cliente.disconnect()
        self.cliente.loop_stop()

    def publicar_manual(self, orden: dict) -> bool:
        topico = f"micro/{self.equipo}/actuador/{orden['actuador']}/cmd"
        if not self.conectado.is_set():
            return False
        info = self.cliente.publish(
            topico,
            json.dumps(orden, ensure_ascii=False),
            qos=1,
            retain=False,
        )
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def _al_conectar(self, cliente, userdata, flags, codigo, propiedades):
        if codigo.is_failure:
            log.error("El broker rechazó la conexión del backend: %s", codigo)
            return
        self.conectado.set()
        cliente.subscribe(f"micro/{self.equipo}/#", qos=1)
        log.info("Backend conectado a MQTT %s:%s", self.host, self.port)

    def _al_desconectar(self, cliente, userdata, flags, codigo, propiedades):
        self.conectado.clear()
        log.warning("Backend desconectado de MQTT: %s", codigo)

    def _al_suscribir(self, cliente, userdata, mid, codigos, propiedades):
        if any(codigo.is_failure for codigo in codigos):
            log.error("El broker negó una suscripción MQTT del backend")

    def _emitir(self, tipo: str, datos: dict) -> None:
        if self.on_event:
            self.on_event({"tipo": tipo, "datos": datos})

    def _al_recibir(self, cliente, userdata, mensaje):
        try:
            texto = mensaje.payload.decode("utf-8", errors="replace")
            payload = json.loads(texto)
            if not isinstance(payload, dict):
                raise ValueError("payload MQTT debe ser un objeto JSON")
            topico = mensaje.topic
            partes = topico.split("/")
            if len(partes) < 4 or partes[0] != "micro" or partes[1] != self.equipo:
                return

            if partes[2] == "nodo" and partes[4] == "telemetria":
                nodo = partes[3]
                lecturas = payload.get("lecturas")
                if isinstance(lecturas, dict):
                    lecturas = self._validar_lecturas(lecturas)
                else:
                    lecturas = self._validar_lecturas(payload)
                limpio = dict(payload)
                limpio["lecturas"] = lecturas
                fila = self.db.guardar_lectura(nodo, limpio)
                self._emitir("lectura", fila)
            elif partes[2] == "nodo" and partes[4] == "estado":
                nodo = partes[3]
                fila = self.db.guardar_estado_nodo(nodo, payload)
                self._emitir("estado_nodo", fila)
            elif partes[2] == "actuador" and partes[4] == "estado":
                actuador = partes[3]
                fila = self.db.guardar_estado_actuador(actuador, payload)
                self._emitir("estado_actuador", fila)
            elif partes[2] == "agente" and len(partes) >= 4:
                fila = self.db.guardar_decision(payload)
                self._emitir("decision_agente", fila)
            elif partes[2] == "cluster" and partes[3] == "lider":
                fila = self.db.guardar_estado_cluster(payload)
                self._emitir("estado_cluster", fila)
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            log.warning("Mensaje MQTT inválido en %s: %s", mensaje.topic, exc)

    @staticmethod
    def _validar_lecturas(lecturas: dict) -> dict:
        limpio = dict(lecturas)
        for variable, (minimo, maximo) in RANGOS.items():
            if variable not in limpio:
                continue
            valor = limpio[variable]
            if valor is None:
                limpio[variable] = None
                continue
            if isinstance(valor, bool) or not isinstance(valor, (int, float)):
                raise ValueError(f"{variable} no es numérica")
            valor = float(valor)
            if not math.isfinite(valor) or not minimo <= valor <= maximo:
                raise ValueError(f"{variable} fuera de rango")
            limpio[variable] = valor
        return limpio
