from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

from backend.database import BaseDatos
from puente.configuracion import cargar_env
from puente.ordenes import FORMATO_ID, ValidadorOrdenes, leer_fecha

log = logging.getLogger("backend.mqtt")

RANGOS = {
    "temp_C": (0, 50),
    "hum_pct": (20, 90),
    "luz_lux": (0, 65535),
    "dist_cm": (2, 400),
    "bpm": (0, 240),
    "movimiento": (0, 1),
}


class ClienteMQTT:
    def __init__(
        self,
        db: BaseDatos,
        equipo: str | None = None,
        on_event: Callable[[dict], None] | None = None,
    ):
        cargar_env()
        self.db = db
        self.equipo = equipo or os.environ.get("EQUIPO_ID", "eq07")
        self.simulacion = os.environ.get("EQ07_SIMULACION") == "1"
        self.presentacion = not self.simulacion and os.environ.get("EQ07_PRESENTACION") == "1"
        self.confirma_listo = os.environ.get("EQ07_CONFIRMA_LISTO") == "1"
        self._ultima_confirmacion = float("-inf")
        self.on_event = on_event
        self.host = os.environ.get("MQTT_BROKER_HOST", "localhost")
        self.port = int(os.environ.get("MQTT_BROKER_PORT", "8883"))
        self.username = os.environ.get("MQTT_USERNAME") or "backend"
        self.password = os.environ.get("MQTT_PASSWORD") or os.environ.get("MQTT_PASS_BACKEND")
        self.validador = ValidadorOrdenes("led", ("encender", "apagar"), ("manual",), (10, 300), 600)
        ca = os.environ.get("MQTT_CA_CERT")
        self.ca = ca or None
        self.conectado = threading.Event()
        self.cliente = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=os.environ.get("BACKEND_MQTT_CLIENT_ID") or f"backend-{self.equipo}",
            clean_session=False,
        )
        if self.username:
            self.cliente.username_pw_set(self.username, self.password or "")
        if self.ca:
            self.cliente.tls_set(ca_certs=self.ca)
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
        return self._publicar(f"micro/{self.equipo}/actuador/{orden['actuador']}/cmd", orden)

    def publicar_prueba_led(self, solicitud: dict) -> bool:
        return self._publicar(f"micro/{self.equipo}/actuador/led/prueba", solicitud)

    def _publicar(self, topico: str, orden: dict) -> bool:
        if not self.conectado.is_set():
            return False
        info = self.cliente.publish(
            topico,
            json.dumps(orden, ensure_ascii=False),
            qos=1,
            retain=False,
        )
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            return False
        try:
            info.wait_for_publish(timeout=3)
            return info.is_published()
        except RuntimeError:
            return False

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
            payload = json.loads(texto, parse_constant=_constante_invalida)
            if not isinstance(payload, dict):
                raise ValueError("payload MQTT debe ser un objeto JSON")
            simulada = payload.get("simulado", False)
            if type(simulada) is not bool:
                raise ValueError("simulado debe ser booleano")
            topico = mensaje.topic
            partes = topico.split("/")
            if len(partes) < 4 or partes[0] != "micro" or partes[1] != self.equipo:
                return

            if partes[2] == "demo":
                if not (self.presentacion and simulada and len(partes) == 6
                        and partes[3:5] == ["nodo", "n2"] and partes[5] in {"telemetria", "estado"}):
                    return
                partes = partes[:2] + partes[3:]
            elif (simulada and not self.simulacion) or (self.presentacion and partes[2:4] == ["nodo", "n2"]):
                return

            if len(partes) == 5 and partes[2] == "nodo" and partes[4] in {"telemetria", "estado"}:
                nodo = partes[3]
                if payload.get("nodo", nodo) != nodo or not FORMATO_ID.fullmatch(nodo):
                    raise ValueError("nodo incompatible con el tópico")
                if partes[4] == "telemetria":
                    lecturas = payload.get("lecturas", payload)
                    if not isinstance(lecturas, dict):
                        raise ValueError("lecturas debe ser un objeto")
                    ts = leer_fecha(payload.get("ts"))
                    if ts is None:
                        raise ValueError("telemetría sin timestamp UTC válido")
                    payload["ts"] = ts.strftime("%Y-%m-%dT%H:%M:%SZ")
                    payload["lecturas"] = self._validar_lecturas(lecturas)
                    fila = self.db.guardar_lectura(nodo, payload)
                    self._emitir("lectura", fila)
                    if self.confirma_listo and nodo == "n1" and simulada == self.simulacion:
                        ahora = time.monotonic()
                        edad = (datetime.now(timezone.utc) - ts).total_seconds()
                        if -2 <= edad < 6 and ahora - self._ultima_confirmacion >= 4:
                            cliente.publish(
                                f"micro/{self.equipo}/nodo/n1/recibido",
                                json.dumps({"seq": fila["seq"], "ts": fila["ts"]}), qos=1, retain=False,
                            )
                            self._ultima_confirmacion = ahora
                else:
                    fila = self.db.guardar_estado_nodo(nodo, payload)
                    self._emitir("estado_nodo", fila)
            elif len(partes) == 5 and partes[2] == "actuador" and partes[4] == "estado":
                actuador = partes[3]
                fila = self.db.guardar_estado_actuador(actuador, payload)
                self._emitir("estado_actuador", fila)
            elif partes[2:] == ["actuador", "led", "cmd"] and payload.get("origen") == "manual":
                if getattr(mensaje, "retain", False):
                    return
                orden, motivo = self.validador.validar(texto)
                if orden is None:
                    raise ValueError(motivo)
                self.db.guardar_orden_manual(orden, publicado=True)
            elif partes[2:] == ["agente", "decision"]:
                if not all(isinstance(payload.get(campo), str) for campo in ("id", "accion", "motivo")):
                    raise ValueError("decisión sin identificador, acción o motivo")
                if payload.get("prediccion") is not None and not isinstance(payload["prediccion"], dict):
                    raise ValueError("predicción inválida")
                fila = self.db.guardar_decision(payload)
                self._emitir("decision_agente", fila)
            elif partes[2:] == ["cluster", "lider"]:
                if not isinstance(payload.get("lider"), str) or leer_fecha(payload.get("ts")) is None:
                    raise ValueError("latido de líder inválido")
                if any(type(payload.get(campo)) is not int for campo in ("prioridad", "termino", "seq")):
                    raise ValueError("latido de líder sin prioridad, término o secuencia")
                fila = self.db.guardar_estado_cluster(payload)
                self._emitir("estado_cluster", fila)
        except (ValueError, TypeError, OverflowError) as exc:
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
            if variable == "movimiento" and valor not in (0, 1):
                raise ValueError("movimiento debe ser cero o uno")
            limpio[variable] = valor
        return {variable: limpio[variable] for variable in RANGOS if variable in limpio}


def _constante_invalida(valor: str) -> None:
    raise ValueError(f"El valor {valor} no pertenece a JSON")
