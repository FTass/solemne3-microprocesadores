"""Puente serie → MQTT de un nodo (equipo 07). Adaptado del soleme_captura.py de la Solemne 2.

Lee las tramas del Arduino por USB, descarta las lecturas inválidas, les agrega la hora UTC,
las guarda en la cola local con su seq y las publica en micro/eq07/nodo/{id}/telemetria (QoS 1).
Publica el estado del nodo (retenido, con Last Will) y, si el nodo tiene actuador, recibe las
órdenes, las valida y se las pasa al Arduino.

Uso, desde la raíz del repo:
    python -m puente.soleme_captura --nodo n1
    python -m puente.soleme_captura --nodo n2 --puerto /dev/ttyUSB0 --broker 192.168.1.10
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import signal
import sys
import threading
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import paho.mqtt.client as mqtt
import serial
from serial.tools import list_ports

from puente.cola_local import ColaLocal
from puente.conexion_mqtt import ConexionMQTT
from puente.configuracion import ENV_DEFECTO, cargar_env
from puente.lecturas import ParserLecturas
from puente.ordenes import ValidadorOrdenes
from puente.senales_led import PATRONES_SERIE, SenalesLed, validar_prueba

CARPETA = Path(__file__).resolve().parent
CONFIG_DEFECTO = CARPETA / "config.toml"
LATIDO = '{"latido":1}'  # PC → Arduino: el puente y el broker siguen vivos


class FuenteSerie:
    """Puerto USB del Arduino. Si se desconecta, lo vuelve a buscar solo."""

    def __init__(self, puerto: str, baudios: int, reintento_s: float, log: logging.Logger):
        self.puerto, self.baudios, self.reintento_s, self.log = puerto, baudios, reintento_s, log
        self._serie = None
        self._ultimo_intento = 0.0
        self._avisado = False  # para no repetir el mismo aviso cada 2 s
        self._pendiente = bytearray()
        self._trama_larga = False

    @property
    def abierta(self) -> bool:
        return self._serie is not None

    def leer_linea(self) -> str | None:
        if self._serie is None and not self._abrir():
            time.sleep(0.5)
            return None
        try:
            crudo = self._serie.read_until(size=512)  # espera hasta 0,5 s
        except (serial.SerialException, OSError) as error:
            self.log.error("Se desconectó el Arduino (%s): %s", self._serie.port, error)
            self.cerrar()
            return None
        fin_de_linea = crudo.endswith(b"\n")
        if len(self._pendiente) + len(crudo) > 512:
            self._trama_larga = True
            self._pendiente.clear()
        if self._trama_larga:
            if fin_de_linea:
                self._trama_larga = False
            return None
        self._pendiente.extend(crudo)
        if not fin_de_linea:
            return None
        linea = self._pendiente.decode("utf-8", errors="replace").strip()
        self._pendiente.clear()
        return linea or None

    def escribir(self, linea: str) -> bool:
        if self._serie is None:
            return False
        try:
            self._serie.write((linea + "\n").encode("utf-8"))
            return True
        except (serial.SerialException, OSError) as error:
            self.log.error("No se pudo escribir al Arduino: %s", error)
            self.cerrar()
            return False

    def cerrar(self) -> None:
        if self._serie is not None:
            try:
                self._serie.close()
            except (serial.SerialException, OSError):
                pass
        self._serie = None
        self._pendiente.clear()
        self._trama_larga = False

    def _abrir(self) -> bool:
        if time.monotonic() - self._ultimo_intento < self.reintento_s:
            return False
        self._ultimo_intento = time.monotonic()
        ruta = self._buscar_usb() if self.puerto == "auto" else self.puerto
        if not ruta:
            return False
        try:
            self._serie = serial.Serial(
                ruta, self.baudios, timeout=0.5, write_timeout=0.5,
                exclusive=True if os.name == "posix" else None,
            )
            if sys.platform == "linux" and Path(ruta).resolve().name.startswith(("ttyACM", "ttyUSB")):
                # Impide nuevas aperturas del TTY, incluso si el otro programa ignora flock.
                import fcntl
                import termios

                fcntl.ioctl(self._serie.fileno(), termios.TIOCEXCL)
            time.sleep(2)  # el Arduino Uno se reinicia al abrir el puerto
            self._serie.reset_input_buffer()
        except (serial.SerialException, OSError) as error:
            self.cerrar()
            if not self._avisado:
                self.log.warning("No se pudo abrir %s: %s (se sigue intentando)", ruta, error)
                self._avisado = True
            return False
        self._avisado = False
        self.log.info("Arduino conectado en %s a %d bps", ruta, self.baudios)
        return True

    @staticmethod
    def _buscar_usb() -> str | None:
        """Primer puerto USB: ttyACM (Uno original), ttyUSB (clon CH340) o COMx en Windows."""
        usb = sorted(p.device for p in list_ports.comports() if p.vid is not None)
        return usb[0] if usb else None


class Puente:
    """Une la fuente de datos (serie o simulador), la cola local y el broker para un nodo."""

    def __init__(self, nodo, equipo, fuente, parser, cola, conexion, validador=None,
                 actuador="", sin_datos_s=10, latido_s=20, simulado=False, log=None, *,
                 presentacion=False):
        self.nodo, self.fuente, self.parser, self.cola, self.conexion = nodo, fuente, parser, cola, conexion
        self.validador, self.actuador, self.sin_datos_s, self.simulado = validador, actuador, sin_datos_s, simulado
        self.latido_s = latido_s
        self.log = log or logging.getLogger(f"puente.{nodo}")
        base = f"micro/{equipo}/demo" if presentacion else f"micro/{equipo}"
        self.topico_telemetria = f"{base}/nodo/{nodo}/telemetria"
        self.topico_estado = f"{base}/nodo/{nodo}/estado"
        self.topico_actuador = f"{base}/actuador/{actuador}/estado" if actuador else None
        self.senales_led = SenalesLed(equipo) if actuador == "led" else None
        self._actuador_apagado = False
        self._patron_pendiente = None
        self._reintentar_patron = 0.0
        self._ultimo_nodo_online = False
        self._detener = threading.Event()
        self._hay_datos = threading.Event()
        self._ultima_linea = float("-inf")
        self._estado = None
        self._ultimo_estado = float("-inf")
        self._inicio = time.monotonic()
        self._ultimo_latido = float("-inf")

    def ejecutar(self) -> None:
        """Bucle principal: lee el Arduino, revisa el estado y atiende órdenes hasta que se detiene."""
        self.conexion.iniciar()
        despachador = threading.Thread(target=self._despachar, name=f"despacho-{self.nodo}", daemon=True)
        despachador.start()
        try:
            while not self._detener.is_set():
                linea = self.fuente.leer_linea()
                if linea and self._procesar(linea):
                    self._ultima_linea = time.monotonic()
                self._revisar_estado()
                self._atender_ordenes()
                self._enviar_latido()
                if self.senales_led:
                    self._atender_senales_led()
        finally:
            self._detener.set()
            self._cerrar(despachador)

    def detener(self) -> None:
        self._detener.set()

    def _procesar(self, linea: str) -> bool:
        if linea.startswith("{"):
            datos = _json_o_none(linea)
            if isinstance(datos, dict):
                if datos.get("nodo", self.nodo) != self.nodo:
                    self.log.warning("Trama de otro nodo: %r", linea[:120])
                    return False
                if self.actuador and self.actuador in datos:
                    self._publicar_estado_actuador(datos)
                    return True
        resultado = self.parser.parsear(linea)
        if resultado is None:
            self.log.warning("Trama ignorada: %r", linea[:120])
            return False
        lecturas, descartes = resultado
        for motivo in descartes:
            self.log.warning("Lectura descartada: %s", motivo)
        if not lecturas:
            return False
        mensaje = {"nodo": self.nodo, "seq": None, "ts": ts_utc(), "lecturas": lecturas}
        if self.simulado:
            mensaje["simulado"] = True
        seq = self.cola.encolar(self.topico_telemetria, mensaje)  # se guarda antes de publicar
        self._hay_datos.set()
        self.log.info("seq %d en cola: %s", seq, json.dumps(lecturas))
        return True

    def _despachar(self) -> None:
        """Hilo que vacía la cola en orden: publica un mensaje y espera su PUBACK antes de seguir."""
        en_vuelo = None  # (seq, info) publicado y todavía sin PUBACK
        while not self._detener.is_set():
            if en_vuelo is None:
                if not self.conexion.conectado.wait(timeout=1):
                    continue
                siguiente = self.cola.siguiente()
                if siguiente is None:
                    self._hay_datos.wait(timeout=1)
                    self._hay_datos.clear()
                    continue
                seq, topico, texto = siguiente
                info = self.conexion.publicar(topico, texto)
                if info.rc != mqtt.MQTT_ERR_SUCCESS:  # se cortó justo ahora: se reintenta al reconectar
                    time.sleep(1)
                    continue
                en_vuelo = (seq, info)
            seq, info = en_vuelo
            # Si el broker se cae mientras se espera, paho reenvía este mismo mensaje al reconectar.
            try:
                info.wait_for_publish(timeout=1)
            except RuntimeError as exc:
                self.log.warning("Publicación pendiente seq %s: %s", seq, exc)
                en_vuelo = None
                self._detener.wait(1)
                continue
            if info.is_published():
                self.cola.marcar_enviado(seq)
                en_vuelo = None

    def _revisar_estado(self) -> None:
        """Online mientras lleguen líneas del Arduino. Si se desconecta el USB, el Last Will no sirve
        (el puente sigue conectado al broker), así que el puente publica "offline" él mismo."""
        ahora = time.monotonic()
        vivo = self.fuente.abierta and ahora - self._ultima_linea < self.sin_datos_s
        if not vivo and self._estado is None and ahora - self._inicio < self.sin_datos_s:
            return  # recién partió: se le da tiempo al Arduino, que se reinicia al abrir el puerto
        if vivo and (self._estado != "online" or ahora - self._ultimo_estado >= 15):
            self._publicar_estado("online")
        elif not vivo and self._estado != "offline":
            self._publicar_estado("offline", "sin_datos" if self.fuente.abierta else "usb_desconectado")

    def _publicar_estado(self, estado: str, motivo: str | None = None):
        mensaje = {"nodo": self.nodo, "estado": estado, "ts": ts_utc()}
        if motivo:
            mensaje["motivo"] = motivo
        if self.simulado:
            mensaje["simulado"] = True
        self._estado = estado
        self._ultimo_estado = time.monotonic()
        self.log.info("Nodo %s %s", estado, f"({motivo})" if motivo else "")
        return self.conexion.publicar_retenido(self.topico_estado, mensaje)

    def _publicar_estado_actuador(self, datos: dict) -> None:
        """Reenvía retenido lo que el Arduino reporta del actuador."""
        mensaje = {"actuador": self.actuador, "estado": datos[self.actuador], "nodo": self.nodo, "ts": ts_utc()}
        for clave in ("id", "restante_s", "patron"):
            if clave in datos:
                mensaje[clave] = datos[clave]
        if self.simulado:
            mensaje["simulado"] = True
        self._actuador_apagado = mensaje["estado"] == "apagado" and mensaje.get("id") != "modo_seguro"
        if self._patron_pendiente and datos[self.actuador] == "parpadeando":
            id_orden, patron, _ = self._patron_pendiente
            if datos.get("id") == id_orden:
                self.senales_led.enviado(patron)
                if patron == "prueba":
                    self.cola.registrar_orden(id_orden)
                self._patron_pendiente = None
        self.conexion.publicar_retenido(self.topico_actuador, mensaje)
        self.log.info("Actuador %s: %s (orden=%s, patrón=%s)", self.actuador, datos[self.actuador],
                      datos.get("id") or "sin orden", datos.get("patron") or "ninguno")

    def _atender_senales_led(self):
        senales = self.senales_led
        online = self._estado == "online" and self.conexion.conectado.is_set()
        if not online and self._ultimo_nodo_online:
            senales.desconectar()
            self._actuador_apagado = False
            self._patron_pendiente = None
        self._ultimo_nodo_online = online
        ahora = datetime.now(timezone.utc)

        while not self.conexion.senales.empty():
            evento, texto = self.conexion.senales.get_nowait()
            datos = _json_o_none(texto)
            if not isinstance(datos, dict):
                continue
            if evento != "prueba":
                senales.observar(evento, datos, ahora)
                continue
            id_orden = validar_prueba(datos, ahora)
            if (id_orden and online and self._actuador_apagado and self._patron_pendiente is None
                    and not self.cola.orden_vista(id_orden)):
                self._programar_patron(id_orden, "prueba")

        if not online or not self._actuador_apagado:
            return
        if self._patron_pendiente is None:
            patron = senales.siguiente(ahora)
            if patron is None:
                return
            self._programar_patron(senales.id_automatico(), patron)
        id_orden, patron, vence = self._patron_pendiente
        instante = time.monotonic()
        if instante >= vence:
            self.log.warning("Arduino no confirmó el patrón %s (%s)", patron, id_orden)
            senales.enviado(patron)
            self._patron_pendiente = None
        elif instante >= self._reintentar_patron:
            # Reenviar el mismo ID deja que el firmware descarte duplicados.
            linea = json.dumps({"p": PATRONES_SERIE[patron], "id": id_orden}, separators=(",", ":"))
            self.log.info("Enviando patrón %s (%s) por serie", patron, id_orden)
            self.fuente.escribir(linea)
            self._reintentar_patron = instante + 1.5

    def _programar_patron(self, id_orden, patron):
        self._patron_pendiente = (id_orden, patron, time.monotonic() + 6)
        self._reintentar_patron = 0

    def _atender_ordenes(self) -> None:
        while True:
            try:
                texto = self.conexion.ordenes.get_nowait()
            except queue.Empty:
                return
            orden, motivo = self.validador.validar(texto)
            if orden and self.cola.orden_vista(orden["id"]):
                orden, motivo = None, "repetida"
            if orden and orden["origen"] == "agente" and self.cola.prioridad_manual_activa():
                orden, motivo = None, "prioridad_manual"
            if orden and not self.fuente.abierta:
                orden, motivo = None, "arduino_desconectado"
            if orden is None:
                self.log.warning("Orden rechazada (%s): %s", motivo, texto[:200])
                continue
            linea = self.validador.linea_serie(orden)
            if self.fuente.escribir(linea):
                self._actuador_apagado = False  # esperar que el Arduino confirme el estado de la orden
                self.cola.registrar_orden(orden["id"], manual=orden["origen"] == "manual")
                self.log.info("Orden %s enviada al Arduino: %s", orden["id"], linea)

    def _enviar_latido(self) -> None:
        """Le avisa cada latido_s al nodo con actuador que el puente y el broker siguen vivos.
        Si deja de llegar (se cayó el puente, el PC o el broker), el firmware pasa a modo seguro a los 60 s."""
        if not self.actuador or not self.conexion.conectado.is_set() or not self.fuente.abierta:
            return
        if time.monotonic() - self._ultimo_latido >= self.latido_s and self.fuente.escribir(LATIDO):
            self._ultimo_latido = time.monotonic()

    def _cerrar(self, despachador: threading.Thread) -> None:
        """Salida ordenada: avisa "offline" (sin Last Will, porque la desconexión es limpia)."""
        info = self._publicar_estado("offline", "puente_detenido")
        if info is not None:
            try:
                info.wait_for_publish(timeout=2)
            except (RuntimeError, ValueError):
                pass
        despachador.join(timeout=2)
        self.conexion.detener()
        self.fuente.cerrar()
        self.cola.cerrar()


def ts_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_o_none(texto: str):
    try:
        return json.loads(texto)
    except ValueError:
        return None


def cargar_config(ruta: Path) -> dict:
    with open(ruta, "rb") as archivo:
        return tomllib.load(archivo)


def armar_puente(nodo: str, cfg: dict, broker: str | None, fuente, parser, cliente: str,
                 simulado: bool = False, log=None, *, presentacion: bool = False) -> Puente:
    """Arma cola, conexión y validador de un nodo a partir de la config y del .env."""
    if nodo not in cfg["nodos"]:
        raise SystemExit(f"El nodo {nodo} no está en config.toml")
    cfg_nodo = cfg["nodos"][nodo]
    if presentacion and (nodo != "n2" or not simulado or cfg_nodo.get("actuador")):
        raise ValueError("La presentación solo admite simular n2 como nodo de sensores")
    log = log or logging.getLogger(f"puente.{nodo}")

    equipo = os.environ.get("EQUIPO_ID") or cfg["equipo"]
    if "XX" in equipo.upper():
        raise SystemExit("EQUIPO_ID sigue como eqXX en el .env")
    clave = os.environ.get(cfg_nodo["clave_env"])
    if not clave:
        raise SystemExit(f"Falta {cfg_nodo['clave_env']} en el .env")

    host = os.environ.get("MQTT_BROKER_HOST") or cfg["mqtt"]["host"]
    tls = cfg["mqtt"]["tls"]
    puerto = int(os.environ.get("MQTT_BROKER_PORT") or cfg["mqtt"]["puerto_tls" if tls else "puerto"])
    if broker:  # --broker host[:puerto]
        host, _, resto = broker.partition(":")
        puerto = int(resto) if resto else puerto
    ca = None
    if tls:
        ca = Path(os.environ.get("MQTT_CA_CERT") or CARPETA.parent / cfg["mqtt"]["ca"])
        if not ca.exists():
            raise SystemExit(f"Falta {ca}: corre broker/crear_certificados.sh o copia el ca.crt del broker")

    carpeta = Path(os.environ.get("PUENTE_COLA_DIR") or CARPETA / cfg["cola"]["carpeta"])
    carpeta.mkdir(parents=True, exist_ok=True)
    cola = ColaLocal(carpeta / f"{cliente}.db")

    actuador = cfg_nodo.get("actuador", "")
    ultima_voluntad = {"nodo": nodo, "estado": "offline", "motivo": "puente_caido"}
    if simulado:
        ultima_voluntad["simulado"] = True
    base = f"micro/{equipo}/demo" if presentacion else f"micro/{equipo}"
    conexion = ConexionMQTT(
        cliente_id=f"{equipo}-{cliente}",
        usuario=cfg_nodo["usuario"],
        clave=clave,
        host=host,
        puerto=puerto,
        keepalive_s=cfg["mqtt"]["keepalive_s"],
        topico_estado=f"{base}/nodo/{nodo}/estado",
        ultima_voluntad=ultima_voluntad,
        topico_ordenes=f"micro/{equipo}/actuador/{actuador}/cmd" if actuador else None,
        ca=ca,
        log=log,
        topicos_senales={
            f"micro/{equipo}/cluster/lider": "lider",
            f"micro/{equipo}/nodo/{nodo}/recibido": "recibido",
            f"micro/{equipo}/actuador/led/prueba": "prueba",
        } if actuador == "led" else None,
    )
    validador = ValidadorOrdenes(actuador, **cfg["ordenes"]) if actuador else None
    return Puente(nodo, equipo, fuente, parser, cola, conexion, validador, actuador=actuador,
                  sin_datos_s=cfg["serie"]["sin_datos_s"], latido_s=cfg["serie"]["latido_s"],
                  simulado=simulado, log=log, presentacion=presentacion)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Puente serie → MQTT de un nodo")
    parser.add_argument("--nodo", required=True, help="n1 o n2 (bloque de config.toml)")
    parser.add_argument("--puerto", help="puerto serie; por defecto el de config.toml ('auto' = primer USB)")
    parser.add_argument("--baud", type=int, help="velocidad serie; por defecto la de config.toml")
    parser.add_argument("--broker", help="host[:puerto] del broker; por defecto .env o config.toml")
    parser.add_argument("--config", type=Path, default=CONFIG_DEFECTO)
    parser.add_argument("--env", type=Path, default=ENV_DEFECTO)
    parser.add_argument("--simulado", action="store_true", help="Identifica telemetría de un puerto serie virtual")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    cargar_env(args.env)
    cfg = cargar_config(args.config)
    cfg_nodo = cfg["nodos"].get(args.nodo)
    if cfg_nodo is None:
        raise SystemExit(f"El nodo {args.nodo} no está en {args.config}")

    log = logging.getLogger(f"puente.{args.nodo}")
    puerto_env = os.environ.get(f"SERIAL_PORT_{args.nodo.upper()}")
    fuente = FuenteSerie(args.puerto or puerto_env or cfg_nodo["puerto_serie"], args.baud or cfg_nodo["baudios"],
                         cfg["serie"]["reintento_s"], log)
    lector = ParserLecturas(cfg_nodo["formato"], cfg_nodo["campos"], cfg["rangos"])
    cliente = f"{'sim-serie' if args.simulado else 'puente'}-{args.nodo}"
    puente = armar_puente(args.nodo, cfg, args.broker, fuente, lector, cliente=cliente,
                          simulado=args.simulado, log=log)

    signal.signal(signal.SIGTERM, lambda *_: puente.detener())  # systemctl stop / kill
    try:
        puente.ejecutar()
    except KeyboardInterrupt:
        log.info("Detenido con Ctrl+C")


if __name__ == "__main__":
    main()
