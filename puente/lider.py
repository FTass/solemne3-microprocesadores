"""Elección de líder, latido del clúster y detección de modo degradado (equipo 07).

Implementa la redundancia entre las dos máquinas del clúster (Raspberry Pi y PC):
- El líder publica un latido retenido cada 5 s en `micro/{equipo}/cluster/lider` (QoS 1).
- Si el respaldo pasa 15 s sin recibir un latido nuevo, incrementa el `termino` y asume
  como líder automáticamente (< 30 s en la Prueba de Caos 2).
- Reincorporación y anti-split-brain: al arrancar o reconectar, la máquina entra en modo
  de observación y no desplaza a un líder sano; si una partición de red temporal generó
  dos líderes, al volver el bridge ambos desempatan de forma determinista por
  `(termino, prioridad, maquina_id)` y el de menor rango cede inmediatamente a `respaldo`.
- Modo degradado: observa `micro/{equipo}/nodo/+/estado` y el estado del broker local
  para informar si falta algún nodo (`n1`/`n2`) o si se perdió la conexión al broker.
- Expone el estado local en `puente/datos/estado_lider.json` para que `export_dataset.py`,
  `consumir_decision.py` y el backend puedan consultar `es_lider_local()`.

Uso, desde la raíz del repo:
    python -m puente.lider --maquina raspi
    python -m puente.lider --maquina pc --broker 127.0.0.1:8884
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import signal
import sys
import tempfile
import threading
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

CARPETA = Path(__file__).resolve().parent
CONFIG_DEFECTO = CARPETA / "config.toml"
ENV_DEFECTO = CARPETA.parent / ".env"
ESTADO_LIDER_DEFECTO = CARPETA / "datos" / "estado_lider.json"


def _cargar_env(ruta: Path) -> None:
    """Carga VARIABLE=valor del .env sin pisar variables ya definidas en el entorno."""
    if not ruta.exists():
        return
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        os.environ.setdefault(clave.strip(), valor.strip().strip('"'))


def _cargar_config(ruta: Path) -> dict:
    with open(ruta, "rb") as archivo:
        return tomllib.load(archivo)


def ts_utc(ahora: datetime | None = None) -> str:
    dt = ahora if ahora is not None else datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class MaquinaEstadoLider:
    """Máquina de estados determinista para elección de líder y modo degradado.

    Separada del transporte MQTT para poder probarla de forma determinista con reloj
    simulado (sin depender de `time.sleep` ni de brokers externos).
    """

    def __init__(
        self,
        maquina_id: str,
        prioridad: int = 100,
        nodos_esperados: list[str] | tuple[str, ...] = ("n1", "n2"),
        intervalo_latido_s: float = 5.0,
        timeout_lider_s: float = 15.0,
        espera_inicial_s: float | None = None,
        gracia_nodos_s: float = 15.0,
    ):
        if not maquina_id:
            raise ValueError("maquina_id no puede estar vacío")
        if intervalo_latido_s <= 0 or timeout_lider_s <= intervalo_latido_s:
            raise ValueError("timeout_lider_s debe ser mayor que intervalo_latido_s > 0")

        self.maquina_id = maquina_id
        self.prioridad = int(prioridad)
        self.nodos_esperados = list(nodos_esperados)
        self.intervalo_latido_s = float(intervalo_latido_s)
        self.timeout_lider_s = float(timeout_lider_s)
        self.espera_inicial_s = (
            float(espera_inicial_s)
            if espera_inicial_s is not None
            else (intervalo_latido_s + 1.0 if self.prioridad >= 100 else intervalo_latido_s * 2.0 + 1.0)
        )
        self.gracia_nodos_s = float(gracia_nodos_s)

        self.rol: str = "sin_broker"  # sin_broker | iniciando | respaldo | lider
        self.broker_conectado: bool = False
        self.termino: int = 0
        self.seq: int = 0
        self.lider_actual: str | None = None
        self.prioridad_lider: int | None = None

        self._conectado_desde_mono: float | None = None
        self._ultimo_latido_ajeno_mono: float | None = None
        self._firma_ultimo_latido: tuple | None = None
        self._ultimo_envio_mono: float = float("-inf")
        self._espera_post_renuncia_hasta: float | None = None
        self._ultima_firma_degradado: tuple | None = None

        self.nodos: dict[str, dict] = {}
        self.internet_disponible: bool = True

    @property
    def es_lider(self) -> bool:
        return self.broker_conectado and self.rol == "lider"

    def al_conectar_broker(self, ahora_mono: float) -> None:
        self.broker_conectado = True
        self.rol = "iniciando"
        self._conectado_desde_mono = ahora_mono
        self._ultimo_latido_ajeno_mono = None
        self._firma_ultimo_latido = None
        self._espera_post_renuncia_hasta = None
        self._ultimo_envio_mono = float("-inf")

    def al_desconectar_broker(self, ahora_mono: float) -> None:  # noqa: ARG002
        self.broker_conectado = False
        self.rol = "sin_broker"
        self.lider_actual = None
        self.prioridad_lider = None
        self._conectado_desde_mono = None
        self._espera_post_renuncia_hasta = None

    def actualizar_conectividad_internet(self, disponible: bool) -> None:
        self.internet_disponible = bool(disponible)

    def procesar_estado_nodo(self, nodo: str, payload: dict, ahora_mono: float) -> None:
        estado = str(payload.get("estado", "desconocido")).strip().lower() or "desconocido"
        registro = {
            "estado": estado,
            "motivo": payload.get("motivo"),
            "ts": payload.get("ts"),
            "actualizado_mono": ahora_mono,
        }
        self.nodos[nodo] = registro

    def motivos_degradado(self, ahora_mono: float) -> list[str]:
        motivos: list[str] = []
        if not self.broker_conectado:
            motivos.append("sin_broker")
        if not self.internet_disponible:
            motivos.append("sin_internet")

        en_gracia = (
            self._conectado_desde_mono is None
            or (ahora_mono - self._conectado_desde_mono) < self.gracia_nodos_s
        )
        for nodo in self.nodos_esperados:
            info = self.nodos.get(nodo)
            if info is None:
                if not en_gracia:
                    motivos.append(f"nodo_{nodo}_sin_reporte")
            elif info.get("estado") != "online":
                motivos.append(f"nodo_{nodo}_offline")
        return motivos

    def resumen_nodos(self) -> dict[str, str]:
        salida: dict[str, str] = {}
        for nodo in self.nodos_esperados:
            info = self.nodos.get(nodo)
            salida[nodo] = info["estado"] if info else "sin_reporte"
        for nodo, info in self.nodos.items():
            if nodo not in salida:
                salida[nodo] = info["estado"]
        return salida

    def _rango(self, termino: int, prioridad: int, maquina_id: str) -> tuple[int, int, str]:
        return (int(termino), int(prioridad), str(maquina_id))

    def _construir_latido(self, ahora_mono: float, ahora_utc: datetime | None = None) -> dict:
        self.seq += 1
        self._ultimo_envio_mono = ahora_mono
        motivos = self.motivos_degradado(ahora_mono)
        self._ultima_firma_degradado = (tuple(motivos), tuple(sorted(self.resumen_nodos().items())))
        return {
            "lider": self.maquina_id,
            "prioridad": self.prioridad,
            "termino": self.termino,
            "seq": self.seq,
            "ts": ts_utc(ahora_utc),
            "degradado": bool(motivos),
            "motivos_degradado": motivos,
            "nodos": self.resumen_nodos(),
        }

    def _asumir_liderazgo(self, ahora_mono: float, ahora_utc: datetime | None = None) -> dict:
        self.termino += 1
        self.rol = "lider"
        self.lider_actual = self.maquina_id
        self.prioridad_lider = self.prioridad
        self._espera_post_renuncia_hasta = None
        return self._construir_latido(ahora_mono, ahora_utc)

    def procesar_latido(
        self,
        payload: dict,
        ahora_mono: float,
        ahora_utc: datetime | None = None,
    ) -> dict | None:
        """Procesa un mensaje recibido en `micro/{equipo}/cluster/lider`.

        Devuelve un payload de latido si corresponde reafirmar liderazgo de inmediato
        (por ejemplo, tras ganar un desempate de split-brain), o `None`.
        """
        if not self.broker_conectado or not isinstance(payload, dict):
            return None

        termino_msg = int(payload.get("termino") or 0)
        seq_msg = int(payload.get("seq") or 0)
        prioridad_msg = int(payload.get("prioridad") or 0)
        lider_msg = payload.get("lider")
        ts_msg = payload.get("ts")

        # Mensaje de renuncia ordenada del líder saliente
        if lider_msg is None:
            if termino_msg > self.termino:
                self.termino = termino_msg
            if self.rol != "lider":
                anterior = payload.get("anterior")
                if anterior == self.lider_actual or self.lider_actual is None:
                    self.lider_actual = None
                    self.prioridad_lider = None
                    self._ultimo_latido_ajeno_mono = None
                    self._firma_ultimo_latido = None
                    demora = 0.5 if self.prioridad >= 100 else 1.5
                    self._espera_post_renuncia_hasta = ahora_mono + demora
            return None

        lider_str = str(lider_msg)

        # Mensaje propio (eco de la suscripción o mensaje retenido previo a un reinicio)
        if lider_str == self.maquina_id:
            if termino_msg > self.termino:
                self.termino = termino_msg
            if seq_msg > self.seq:
                self.seq = seq_msg
            return None

        # Mensaje de otra máquina del clúster
        firma = (lider_str, termino_msg, seq_msg, ts_msg)
        es_latido_nuevo = firma != self._firma_ultimo_latido

        if self.rol == "lider":
            rango_mio = self._rango(self.termino, self.prioridad, self.maquina_id)
            rango_otro = self._rango(termino_msg, prioridad_msg, lider_str)
            if rango_otro > rango_mio:
                # Split-brain resuelto: cedemos inmediatamente al líder de mayor rango
                self.rol = "respaldo"
                self.lider_actual = lider_str
                self.prioridad_lider = prioridad_msg
                self.termino = max(self.termino, termino_msg)
                self._ultimo_latido_ajeno_mono = ahora_mono
                self._firma_ultimo_latido = firma
                self._espera_post_renuncia_hasta = None
                return None
            # Ganamos el desempate: reafirmamos nuestro liderazgo para que el otro ceda
            self.termino = max(self.termino, termino_msg)
            return self._construir_latido(ahora_mono, ahora_utc)

        # Estamos en "iniciando" o "respaldo": reconocemos al líder remoto
        if termino_msg > self.termino:
            self.termino = termino_msg
        self.rol = "respaldo"
        self.lider_actual = lider_str
        self.prioridad_lider = prioridad_msg
        self._espera_post_renuncia_hasta = None
        if es_latido_nuevo or self._ultimo_latido_ajeno_mono is None:
            self._ultimo_latido_ajeno_mono = ahora_mono
            self._firma_ultimo_latido = firma
        return None

    def tick(self, ahora_mono: float, ahora_utc: datetime | None = None) -> dict | None:
        """Avanza el reloj interno y devuelve un latido a publicar si corresponde."""
        if not self.broker_conectado:
            return None

        if self.rol == "lider":
            motivos = self.motivos_degradado(ahora_mono)
            firma_degradado = (tuple(motivos), tuple(sorted(self.resumen_nodos().items())))
            cambio_estado = (
                firma_degradado != self._ultima_firma_degradado
                and (ahora_mono - self._ultimo_envio_mono) >= 1.0
            )
            toca_latido = (ahora_mono - self._ultimo_envio_mono) >= self.intervalo_latido_s
            if toca_latido or cambio_estado:
                return self._construir_latido(ahora_mono, ahora_utc)
            return None

        # Si el líder anterior renunció ordenadamente, asumimos tras la breve espera
        if self._espera_post_renuncia_hasta is not None:
            if ahora_mono >= self._espera_post_renuncia_hasta:
                return self._asumir_liderazgo(ahora_mono, ahora_utc)
            return None

        if self.rol == "iniciando":
            if (
                self._conectado_desde_mono is not None
                and (ahora_mono - self._conectado_desde_mono) >= self.espera_inicial_s
            ):
                return self._asumir_liderazgo(ahora_mono, ahora_utc)
            return None

        if self.rol == "respaldo":
            if (
                self._ultimo_latido_ajeno_mono is not None
                and (ahora_mono - self._ultimo_latido_ajeno_mono) >= self.timeout_lider_s
            ):
                return self._asumir_liderazgo(ahora_mono, ahora_utc)
            return None

        return None

    def renunciar(self, ahora_utc: datetime | None = None) -> dict | None:
        """Renuncia ordenadamente al liderazgo al detener el servicio."""
        if not self.es_lider:
            return None
        self.rol = "respaldo"
        self.lider_actual = None
        self.prioridad_lider = None
        return {
            "lider": None,
            "estado": "renuncia",
            "anterior": self.maquina_id,
            "termino": self.termino,
            "ts": ts_utc(ahora_utc),
        }

    def snapshot(self, ahora_mono: float, ahora_utc: datetime | None = None) -> dict:
        motivos = self.motivos_degradado(ahora_mono)
        epoch = (
            ahora_utc.timestamp()
            if ahora_utc is not None
            else time.time()
        )
        return {
            "maquina_id": self.maquina_id,
            "prioridad": self.prioridad,
            "rol": self.rol,
            "es_lider": self.es_lider,
            "lider_actual": self.lider_actual,
            "termino": self.termino,
            "seq": self.seq,
            "broker_conectado": self.broker_conectado,
            "degradado": bool(motivos),
            "motivos_degradado": motivos,
            "nodos": self.resumen_nodos(),
            "actualizado_en": ts_utc(ahora_utc),
            "actualizado_epoch": epoch,
        }


def guardar_estado_lider(ruta: str | Path, estado: dict) -> None:
    destino = Path(ruta)
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=destino.parent, prefix=".tmp_lider_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as archivo:
            archivo.write(json.dumps(estado, ensure_ascii=False, indent=2))
        os.replace(tmp, destino)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def leer_estado_lider(ruta: str | Path = ESTADO_LIDER_DEFECTO) -> dict | None:
    archivo = Path(ruta)
    if not archivo.exists():
        return None
    try:
        datos = json.loads(archivo.read_text(encoding="utf-8"))
        return datos if isinstance(datos, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def es_lider_local(
    ruta: str | Path = ESTADO_LIDER_DEFECTO,
    max_edad_s: float = 15.0,
    ahora_epoch: float | None = None,
) -> bool:
    """Devuelve True solo si el estado local indica liderazgo activo y reciente."""
    estado = leer_estado_lider(ruta)
    if not estado:
        return False
    if not estado.get("es_lider") or not estado.get("broker_conectado"):
        return False
    actualizado = estado.get("actualizado_epoch")
    if not isinstance(actualizado, (int, float)):
        return False
    ahora = time.time() if ahora_epoch is None else ahora_epoch
    return 0 <= (ahora - float(actualizado)) <= max_edad_s


def crear_verificador_lider(
    ruta_estado: str | Path | None = None,
    max_edad_s: float = 15.0,
) -> Callable[[], bool]:
    """Devuelve una función `() -> bool` para `export_dataset.py` y `consumir_decision.py`.

    Si existe el archivo de estado mantenido por `puente.lider`, es la fuente autoritativa.
    Si no existe (ej. ejecución manual o CI sin servicio de clúster), recurre al fallback
    provisional `PUENTE_ES_LIDER=1`.
    """
    ruta_env = os.environ.get("CLUSTER_ESTADO_LIDER")
    ruta = Path(ruta_estado) if ruta_estado else (Path(ruta_env) if ruta_env else ESTADO_LIDER_DEFECTO)

    def _verificar() -> bool:
        if ruta.exists():
            return es_lider_local(ruta, max_edad_s=max_edad_s)
        return os.environ.get("PUENTE_ES_LIDER", "0") == "1"

    return _verificar


class MonitorLider:
    """Ejecuta `MaquinaEstadoLider` conectado por MQTT (paho-mqtt 2.x) al broker local."""

    def __init__(
        self,
        maquina: MaquinaEstadoLider,
        equipo: str,
        usuario: str,
        clave: str,
        host: str,
        puerto: int,
        keepalive_s: int = 15,
        ca: Path | None = None,
        ruta_estado: Path = ESTADO_LIDER_DEFECTO,
        log: logging.Logger | None = None,
    ):
        self.maquina = maquina
        self.equipo = equipo
        self.host = host
        self.puerto = puerto
        self.keepalive_s = keepalive_s
        self.ca = ca
        self.ruta_estado = Path(ruta_estado)
        self.log = log or logging.getLogger(f"lider.{maquina.maquina_id}")

        self.topico_lider = f"micro/{equipo}/cluster/lider"
        self.topico_nodos = f"micro/{equipo}/nodo/+/estado"

        self._eventos: queue.Queue[tuple] = queue.Queue()
        self._detener = threading.Event()
        self._rol_anterior: str | None = None
        self._degradado_anterior: bool | None = None
        self._ultimo_guardado = float("-inf")

        import paho.mqtt.client as mqtt

        self._mqtt = mqtt
        cliente_id = f"{equipo}-lider-{maquina.maquina_id}"
        # clean_session=True: al reconectar queremos recibir el estado retenido actual limpio,
        # sin una cola acumulada de latidos viejos.
        self.cliente = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=cliente_id,
            clean_session=True,
        )
        self.cliente.username_pw_set(usuario, clave)
        self.cliente.reconnect_delay_set(min_delay=1, max_delay=5)
        if ca is not None:
            self.cliente.tls_set(ca_certs=str(ca))
        self.cliente.on_connect = self._on_connect
        self.cliente.on_disconnect = self._on_disconnect
        self.cliente.on_message = self._on_message

    def _on_connect(self, cliente, userdata, flags, codigo, propiedades) -> None:
        if codigo.is_failure:
            self.log.error("El broker rechazó la conexión de liderazgo: %s", codigo)
            return
        self.log.info(
            "Conectado al broker %s:%s%s como %s",
            self.host,
            self.puerto,
            " (TLS)" if self.ca else "",
            self.maquina.maquina_id,
        )
        cliente.subscribe([(self.topico_lider, 1), (self.topico_nodos, 1)])
        self._eventos.put(("conectado", time.monotonic()))

    def _on_disconnect(self, cliente, userdata, flags, codigo, propiedades) -> None:
        self.log.warning("Desconectado del broker (%s): rol pasa a sin_broker", codigo)
        self._eventos.put(("desconectado", time.monotonic()))

    def _on_message(self, cliente, userdata, mensaje) -> None:
        texto = mensaje.payload.decode("utf-8", errors="replace")
        try:
            datos = json.loads(texto)
        except ValueError:
            self.log.warning("Mensaje JSON inválido en %s: %r", mensaje.topic, texto[:120])
            return
        self._eventos.put(("mensaje", mensaje.topic, datos, time.monotonic()))

    def _publicar_latido(self, payload: dict) -> None:
        texto = json.dumps(payload, ensure_ascii=False)
        info = self.cliente.publish(self.topico_lider, texto, qos=1, retain=True)
        if info.rc != self._mqtt.MQTT_ERR_SUCCESS:
            self.log.warning("No se pudo publicar latido (rc=%s)", info.rc)

    def _registrar_cambios_y_guardar(self, ahora_mono: float, forzar_guardado: bool = False) -> None:
        snap = self.maquina.snapshot(ahora_mono)
        cambio = (
            snap["rol"] != self._rol_anterior
            or snap["degradado"] != self._degradado_anterior
        )
        if snap["rol"] != self._rol_anterior:
            self.log.info(
                "Cambio de rol: %s -> %s (líder actual=%s, término=%d)",
                self._rol_anterior or "inicio",
                snap["rol"],
                snap["lider_actual"],
                snap["termino"],
            )
            self._rol_anterior = snap["rol"]
        if snap["degradado"] != self._degradado_anterior:
            if snap["degradado"]:
                self.log.warning("Modo degradado ACTIVO: %s", ", ".join(snap["motivos_degradado"]))
            else:
                self.log.info("Modo degradado resuelto: clúster en estado normal")
            self._degradado_anterior = snap["degradado"]

        if cambio or forzar_guardado or (ahora_mono - self._ultimo_guardado) >= 2.0:
            guardar_estado_lider(self.ruta_estado, snap)
            self._ultimo_guardado = ahora_mono

    def _procesar_eventos(self) -> None:
        while True:
            try:
                evento = self._eventos.get_nowait()
            except queue.Empty:
                return
            tipo = evento[0]
            if tipo == "conectado":
                self.maquina.al_conectar_broker(evento[1])
                self._registrar_cambios_y_guardar(evento[1], forzar_guardado=True)
            elif tipo == "desconectado":
                self.maquina.al_desconectar_broker(evento[1])
                self._registrar_cambios_y_guardar(evento[1], forzar_guardado=True)
            elif tipo == "mensaje":
                _, topico, datos, ahora_mono = evento
                if topico == self.topico_lider:
                    respuesta = self.maquina.procesar_latido(datos, ahora_mono)
                    if respuesta is not None:
                        self._publicar_latido(respuesta)
                elif topico.startswith(f"micro/{self.equipo}/nodo/") and topico.endswith("/estado"):
                    partes = topico.split("/")
                    if len(partes) >= 5:
                        nodo = partes[3]
                        self.maquina.procesar_estado_nodo(nodo, datos, ahora_mono)
                self._registrar_cambios_y_guardar(ahora_mono)

    def detener(self) -> None:
        self._detener.set()

    def ejecutar(self) -> None:
        guardar_estado_lider(self.ruta_estado, self.maquina.snapshot(time.monotonic()))
        self.cliente.connect_async(self.host, self.puerto, keepalive=self.keepalive_s)
        self.cliente.loop_start()
        try:
            while not self._detener.is_set():
                self._procesar_eventos()
                ahora = time.monotonic()
                latido = self.maquina.tick(ahora)
                if latido is not None:
                    self._publicar_latido(latido)
                    self._registrar_cambios_y_guardar(ahora, forzar_guardado=True)
                else:
                    self._registrar_cambios_y_guardar(ahora)
                self._detener.wait(timeout=0.5)
        finally:
            self._cerrar()

    def _cerrar(self) -> None:
        renuncia = self.maquina.renunciar()
        if renuncia is not None:
            self.log.info("Renunciando ordenadamente al liderazgo (término=%d)", self.maquina.termino)
            info = self.cliente.publish(
                self.topico_lider,
                json.dumps(renuncia, ensure_ascii=False),
                qos=1,
                retain=True,
            )
            try:
                info.wait_for_publish(timeout=2)
            except (RuntimeError, ValueError):
                pass
        self.maquina.al_desconectar_broker(time.monotonic())
        guardar_estado_lider(self.ruta_estado, self.maquina.snapshot(time.monotonic()))
        self.cliente.disconnect()
        self.cliente.loop_stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Monitor de liderazgo del clúster MQTT (equipo 07)")
    parser.add_argument("--maquina", help="Identificador de máquina (ej. raspi o pc); por defecto CLUSTER_MAQUINA_ID")
    parser.add_argument("--prioridad", type=int, help="Prioridad para desempate (por defecto config.toml o CLUSTER_PRIORIDAD)")
    parser.add_argument("--broker", help="host[:puerto] del broker local; por defecto .env o config.toml")
    parser.add_argument("--sin-tls", action="store_true", help="Conectar sin TLS (solo pruebas locales)")
    parser.add_argument("--ca", type=Path, help="Ruta a ca.crt (sobrescribe config.toml)")
    parser.add_argument("--estado", type=Path, help="Archivo donde guardar el estado local del liderazgo")
    parser.add_argument("--intervalo-latido", type=float, help="Intervalo de latido en segundos (defecto: 5)")
    parser.add_argument("--timeout-lider", type=float, help="Timeout de failover en segundos (defecto: 15)")
    parser.add_argument("--espera-inicial", type=float, help="Espera inicial antes de postularse como líder")
    parser.add_argument("--config", type=Path, default=CONFIG_DEFECTO)
    parser.add_argument("--env", type=Path, default=ENV_DEFECTO)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    _cargar_env(args.env)
    cfg = _cargar_config(args.config)
    cfg_cluster = cfg.get("cluster", {})

    equipo = os.environ.get("EQUIPO_ID") or cfg["equipo"]
    if "XX" in equipo.upper():
        raise SystemExit("EQUIPO_ID sigue como eqXX en el .env")

    maquina_id = args.maquina or os.environ.get("CLUSTER_MAQUINA_ID")
    if not maquina_id:
        raise SystemExit("Indica --maquina (ej. raspi o pc) o configura CLUSTER_MAQUINA_ID en .env")

    prioridades = cfg_cluster.get("prioridades", {"raspi": 100, "pc": 50})
    prioridad_env = os.environ.get("CLUSTER_PRIORIDAD")
    if args.prioridad is not None:
        prioridad = args.prioridad
    elif prioridad_env:
        prioridad = int(prioridad_env)
    else:
        prioridad = int(prioridades.get(maquina_id, 50))

    clave_env = cfg_cluster.get("clave_env", "MQTT_PASS_LIDER")
    clave = os.environ.get(clave_env)
    if not clave:
        raise SystemExit(f"Falta {clave_env} en el .env")

    host = os.environ.get("MQTT_BROKER_HOST") or cfg["mqtt"]["host"]
    tls = (not args.sin_tls) and bool(cfg["mqtt"].get("tls", True))
    if tls:
        puerto = int(cfg["mqtt"].get("puerto_tls", 8883))
    else:
        puerto = int(os.environ.get("MQTT_BROKER_PORT") or cfg["mqtt"].get("puerto", 1883))
    if args.broker:
        host, _, resto = args.broker.partition(":")
        puerto = int(resto) if resto else puerto

    ca: Path | None = None
    if tls:
        ca = args.ca if args.ca else (CARPETA.parent / cfg["mqtt"]["ca"])
        if not ca.exists():
            raise SystemExit(f"Falta {ca}: corre broker/crear_certificados.sh o copia ca.crt")

    ruta_estado = (
        args.estado
        if args.estado
        else (
            Path(os.environ["CLUSTER_ESTADO_LIDER"])
            if os.environ.get("CLUSTER_ESTADO_LIDER")
            else CARPETA / cfg_cluster.get("archivo_estado", "datos/estado_lider.json")
        )
    )

    maquina = MaquinaEstadoLider(
        maquina_id=maquina_id,
        prioridad=prioridad,
        nodos_esperados=cfg_cluster.get("nodos_esperados", ["n1", "n2"]),
        intervalo_latido_s=args.intervalo_latido or float(cfg_cluster.get("intervalo_latido_s", 5.0)),
        timeout_lider_s=args.timeout_lider or float(cfg_cluster.get("timeout_lider_s", 15.0)),
        espera_inicial_s=args.espera_inicial,
        gracia_nodos_s=float(cfg_cluster.get("gracia_nodos_s", 15.0)),
    )

    monitor = MonitorLider(
        maquina=maquina,
        equipo=equipo,
        usuario=cfg_cluster.get("usuario", "lider"),
        clave=clave,
        host=host,
        puerto=puerto,
        keepalive_s=int(cfg["mqtt"].get("keepalive_s", 15)),
        ca=ca,
        ruta_estado=ruta_estado,
    )

    signal.signal(signal.SIGTERM, lambda *_: monitor.detener())
    try:
        monitor.ejecutar()
    except KeyboardInterrupt:
        monitor.log.info("Detenido con Ctrl+C")
    return 0


if __name__ == "__main__":
    sys.exit(main())
