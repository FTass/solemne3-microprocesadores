"""Descarga, validación y publicación de decisiones del agente desde la máquina líder.

Solo la máquina líder descarga `decision.json` y `politicas.json` desde Google Drive
(o caché local si no hay Internet), valida la orden contra guardarraíles, expiración,
idempotencia y prioridad de órdenes manuales (10 min), y recién entonces publica:
  - `micro/{equipo}/actuador/{actuador}/cmd` (QoS 1, no retenido) — solo si la acción es válida
  - `micro/{equipo}/agente/decision`         (QoS 1, no retenido) — decisión y motivo para backend/dashboard

Interfaces para integración con otros integrantes:
  - `es_lider`: función `() -> bool` (provisional: `PUENTE_ES_LIDER=1`).
  - `obtener_ultima_orden_manual`: función `() -> datetime | None` (provisional: archivo JSON local).
  - `PublicadorMQTT`: protocolo `publicar(topic, payload, qos=1, retain=False)`.

Uso (prueba local sin broker):
    python -m puente.consumir_decision --solo-local --publicador-local puente/publicaciones.jsonl --forzar-lider --una-vez
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Protocol

from agente.drive_client import (
    DIR_CACHE_DEFECTO,
    AlmacenAgente,
    crear_cliente_desde_entorno,
)
from agente.memoria import asegurar_utc, iso_utc, parsear_iso
from agente.reglas import validar_orden_para_ejecucion
from puente.lider import crear_verificador_lider
from puente.configuracion import cargar_env

log = logging.getLogger("consumir_decision")
ESTADO_DEFECTO = Path("puente/estado_decision.json")
INTERVALO_DEFECTO_S = 30
MAX_IDS_RECORDADOS = 200


class PublicadorMQTT(Protocol):
    def publicar(self, topic: str, payload: dict, qos: int = 1, retain: bool = False) -> None:
        """Publica un mensaje JSON en un tópico MQTT."""


class PublicadorLocal:
    """Registra publicaciones MQTT en memoria y opcionalmente en un archivo JSONL (desarrollo/pruebas)."""

    def __init__(self, archivo: str | Path | None = None):
        self.archivo = Path(archivo) if archivo else None
        self.mensajes: list[dict] = []

    def publicar(self, topic: str, payload: dict, qos: int = 1, retain: bool = False) -> None:
        item = {"topic": topic, "qos": qos, "retain": retain, "payload": payload}
        self.mensajes.append(item)
        if self.archivo is not None:
            self.archivo.parent.mkdir(parents=True, exist_ok=True)
            with self.archivo.open("a", encoding="utf-8") as f:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")


class PublicadorPahoMQTT:
    """Publicador MQTT usando `paho-mqtt` con credenciales y TLS opcional desde el entorno."""

    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        username: str | None = None,
        password: str | None = None,
        ca_certs: str | Path | None = None,
        timeout: float = 10.0,
    ):
        self.host = host or os.environ.get("MQTT_BROKER_HOST", "localhost")
        self.port = int(port or os.environ.get("MQTT_BROKER_PORT", "1883"))
        if username is not None:
            self.username = username
        else:
            self.username = os.environ.get("MQTT_USERNAME") or ("agente" if os.environ.get("MQTT_PASS_AGENTE") else None)
        if password is not None:
            self.password = password
        else:
            self.password = os.environ.get("MQTT_PASSWORD") or os.environ.get("MQTT_PASS_AGENTE") or None
        ca_env = os.environ.get("MQTT_CA_CERT")
        self.ca_certs = str(ca_certs) if ca_certs is not None else (ca_env or None)
        self.timeout = timeout

    def publicar(self, topic: str, payload: dict, qos: int = 1, retain: bool = False) -> None:
        import paho.mqtt.client as mqtt

        cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
        cliente.connect_timeout = self.timeout
        if self.username:
            cliente.username_pw_set(self.username, self.password or "")
        if self.ca_certs:
            cliente.tls_set(ca_certs=self.ca_certs)
        resultado = None

        def al_conectar(client, userdata, flags, codigo, propiedades):
            nonlocal resultado
            if codigo.is_failure:
                resultado = str(codigo)
            else:
                info = client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=qos, retain=retain)
                if info.rc != mqtt.MQTT_ERR_SUCCESS:
                    resultado = str(info.rc)

        def al_publicar(client, userdata, mid, codigo, propiedades):
            nonlocal resultado
            resultado = str(codigo) if codigo.is_failure else ""

        cliente.on_connect = al_conectar
        cliente.on_publish = al_publicar
        cliente.connect(self.host, self.port, keepalive=15)
        try:
            fin = time.monotonic() + self.timeout
            while resultado is None:
                restante = fin - time.monotonic()
                if restante <= 0:
                    raise TimeoutError(f"MQTT no confirmó {topic}")
                rc = cliente.loop(timeout=min(restante, 1))
                if rc != mqtt.MQTT_ERR_SUCCESS:
                    raise OSError(f"Conexión MQTT interrumpida ({rc})")
            if resultado:
                raise OSError(f"MQTT rechazó {topic}: {resultado}")
        finally:
            cliente.disconnect()


def _leer_estado(ruta: Path) -> dict:
    if not ruta.exists():
        return {"ids_procesados": [], "ejecuciones": [], "ultima_orden_manual": None}
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"ids_procesados": [], "ejecuciones": [], "ultima_orden_manual": None}
    return {
        "ids_procesados": list(datos.get("ids_procesados") or []),
        "ejecuciones": list(datos.get("ejecuciones") or []),
        "ultima_orden_manual": datos.get("ultima_orden_manual"),
    }


def _guardar_estado(ruta: Path, estado: dict) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=ruta.parent, prefix=".tmp_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(estado, ensure_ascii=False, indent=2))
        os.replace(tmp, ruta)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def registrar_orden_manual(ruta_estado: str | Path, momento: datetime | None = None) -> str:
    """Registra la marca temporal de una orden manual para activar prioridad de 10 minutos."""
    ruta = Path(ruta_estado)
    estado = _leer_estado(ruta)
    ts = iso_utc(momento or datetime.now(timezone.utc))
    estado["ultima_orden_manual"] = ts
    _guardar_estado(ruta, estado)
    return ts


def procesar_decision_una_vez(
    almacen: AlmacenAgente,
    es_lider: Callable[[], bool],
    publicador: PublicadorMQTT,
    ruta_estado: str | Path = ESTADO_DEFECTO,
    ahora: datetime | None = None,
    obtener_ultima_orden_manual: Callable[[], datetime | None] | None = None,
    equipo_override: str | None = None,
) -> dict:
    """Descarga `decision.json`, la valida contra `politicas.json` y publica en MQTT si corresponde."""
    if not es_lider():
        return {"procesado": False, "motivo": "no_es_lider"}

    ahora_utc = asegurar_utc(ahora) if ahora is not None else datetime.now(timezone.utc)
    ruta = Path(ruta_estado)
    estado = _leer_estado(ruta)

    # Sincronizar primero pendientes si se recuperó Internet
    sync_info = almacen.sincronizar_pendientes()
    politicas, origen_pol = almacen.cargar_politicas()
    decision, origen_dec = almacen.cargar_decision()

    if not decision:
        return {
            "procesado": False,
            "motivo": "sin_decision",
            "origen_politicas": origen_pol,
            "origen_decision": origen_dec,
            "sync": sync_info,
        }

    dec_id = str(decision.get("id", ""))
    ids_procesados: list[str] = estado["ids_procesados"]
    if dec_id and dec_id in ids_procesados:
        return {
            "procesado": False,
            "motivo": "ya_procesada",
            "id": dec_id,
            "origen_decision": origen_dec,
        }

    ultima_manual = parsear_iso(estado.get("ultima_orden_manual"))
    if obtener_ultima_orden_manual is not None:
        recibida_mqtt = obtener_ultima_orden_manual()
        if recibida_mqtt and (ultima_manual is None or recibida_mqtt > ultima_manual):
            ultima_manual = recibida_mqtt
    if ahora is None:
        ahora_utc = datetime.now(timezone.utc)  # Las consultas remotas pueden demorar.

    # Historial local de acciones ejecutadas por el líder para validar tasa/cooldown localmente
    memoria_local_lider = [
        {"timestamp": e.get("timestamp"), "accion_ejecutada": e.get("accion")}
        for e in estado["ejecuciones"]
    ]

    valida, motivo_validacion = validar_orden_para_ejecucion(
        orden=decision,
        politicas=politicas,
        ahora=ahora_utc,
        ids_procesados=ids_procesados,
        memoria_reciente=memoria_local_lider,
        ultima_orden_manual_ts=ultima_manual,
    )

    equipo = (equipo_override or decision.get("equipo") or politicas["equipo"]).strip() or "eqXX"
    if decision.get("equipo", equipo) != equipo:
        return {"procesado": False, "motivo": "equipo_incorrecto", "id": dec_id}
    if not es_lider():
        return {"procesado": False, "motivo": "no_es_lider"}
    actuador = politicas["actuador"]
    topico_cmd = f"micro/{equipo}/actuador/{actuador}/cmd"
    topico_dec = f"micro/{equipo}/agente/decision"

    comando_publicado = False
    if valida:
        orden_mqtt = {
            "id": decision["id"],
            "actuador": decision["actuador"],
            "accion": decision["accion"],
            "duracion_s": int(decision["duracion_s"]),
            "origen": decision["origen"],
            "motivo": decision["motivo"],
            "expira": decision["expira"],
        }
        publicador.publicar(topico_cmd, orden_mqtt, qos=1, retain=False)
        comando_publicado = True
        estado["ejecuciones"].append(
            {
                "id": decision["id"],
                "timestamp": iso_utc(ahora_utc),
                "accion": decision["accion"],
                "duracion_s": int(decision["duracion_s"]),
            }
        )
        estado["ejecuciones"] = estado["ejecuciones"][-MAX_IDS_RECORDADOS:]
        _guardar_estado(ruta, estado)

    evento_decision = {
        "id": decision.get("id"),
        "equipo": equipo,
        "actuador": decision.get("actuador", actuador),
        "accion": decision.get("accion"),
        "duracion_s": decision.get("duracion_s", 0),
        "origen": decision.get("origen", "agente"),
        "motivo": decision.get("motivo", ""),
        "expira": decision.get("expira"),
        "modo_operacion": decision.get("modo_operacion", "reglas"),
        "prediccion": decision.get("prediccion"),
        "bloqueada_por": decision.get("bloqueada_por"),
        "generado_en": decision.get("generado_en"),
        "aplicada": comando_publicado,
        "validacion": motivo_validacion,
        "procesado_en": iso_utc(ahora_utc),
        "origen_decision": origen_dec,
        "simulado": os.environ.get("EQ07_SIMULACION") == "1",
    }
    publicador.publicar(topico_dec, evento_decision, qos=1, retain=False)

    if dec_id:
        ids_procesados.append(dec_id)
        estado["ids_procesados"] = ids_procesados[-MAX_IDS_RECORDADOS:]
    _guardar_estado(ruta, estado)

    return {
        "procesado": True,
        "id": dec_id,
        "comando_publicado": comando_publicado,
        "validacion": motivo_validacion,
        "topico_cmd": topico_cmd if comando_publicado else None,
        "topico_decision": topico_dec,
        "origen_decision": origen_dec,
        "origen_politicas": origen_pol,
    }


def ejecutar_bucle(
    almacen: AlmacenAgente,
    es_lider: Callable[[], bool],
    publicador: PublicadorMQTT,
    ruta_estado: str | Path,
    intervalo_s: int = INTERVALO_DEFECTO_S,
    equipo_override: str | None = None,
    evaluar=None,
    obtener_ultima_orden_manual=None,
) -> None:
    while True:
        inicio = time.monotonic()
        try:
            res = procesar_decision_una_vez(
                almacen=almacen,
                es_lider=es_lider,
                publicador=publicador,
                ruta_estado=ruta_estado,
                equipo_override=equipo_override,
                obtener_ultima_orden_manual=obtener_ultima_orden_manual,
            )
            if evaluar and not res.get("comando_publicado") and es_lider() and evaluar():
                res = procesar_decision_una_vez(
                    almacen, es_lider, publicador, ruta_estado,
                    obtener_ultima_orden_manual=obtener_ultima_orden_manual,
                    equipo_override=equipo_override,
                )
            log.info(json.dumps(res, ensure_ascii=False))
        except Exception:
            log.exception("Error al procesar decisión del agente; se reintentará")
        time.sleep(max(0.0, intervalo_s - (time.monotonic() - inicio)))


def main(argv: list[str] | None = None) -> int:
    cargar_env()
    parser = argparse.ArgumentParser(
        description="Descarga y valida decision.json desde la máquina líder para publicar en MQTT."
    )
    parser.add_argument("--cache-dir", default=str(DIR_CACHE_DEFECTO))
    parser.add_argument("--estado", default=str(ESTADO_DEFECTO))
    parser.add_argument("--estado-lider", help="Ruta al estado_lider.json mantenido por puente.lider")
    parser.add_argument("--intervalo", type=int, default=INTERVALO_DEFECTO_S)
    parser.add_argument("--equipo", default=os.environ.get("EQUIPO_ID"))
    parser.add_argument("--una-vez", action="store_true")
    parser.add_argument("--forzar-lider", action="store_true", help="Solo para pruebas locales")
    parser.add_argument("--solo-local", action="store_true", help="Lee desde caché local sin conectar a Drive")
    parser.add_argument("--desde-sqlite", action="store_true", help="Ejecuta también el ciclo del agente con lecturas recientes")
    parser.add_argument(
        "--publicador-local",
        help="Guarda mensajes MQTT en este archivo JSONL en vez de conectar a Mosquitto",
    )
    parser.add_argument(
        "--registrar-orden-manual",
        action="store_true",
        help="Registra una orden manual en el estado local (activa prioridad de 10 min) y sale.",
    )
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.registrar_orden_manual:
        ts = registrar_orden_manual(args.estado)
        print(json.dumps({"ultima_orden_manual": ts}, ensure_ascii=False))
        return 0

    cliente = None if args.solo_local else crear_cliente_desde_entorno()
    almacen = AlmacenAgente(cliente_remoto=cliente, cache_dir=args.cache_dir)
    es_lider = (lambda: True) if args.forzar_lider else crear_verificador_lider(args.estado_lider)
    publicador: PublicadorMQTT = (
        PublicadorLocal(args.publicador_local) if args.publicador_local else PublicadorPahoMQTT()
    )

    ruta_db = Path(os.environ.get("BACKEND_DB") or "backend/datos/backend.sqlite")
    db = None
    evaluar = None
    if args.desde_sqlite or ruta_db.is_file():
        from backend.database import BaseDatos

        db = BaseDatos(ruta_db)
    if args.desde_sqlite:
        from agente.agente import crear_ciclo_sqlite

        evaluar = crear_ciclo_sqlite(db, almacen, es_lider, args.equipo)

    if args.una_vez:
        if evaluar and es_lider():
            evaluar()
        res = procesar_decision_una_vez(
            almacen=almacen,
            es_lider=es_lider,
            publicador=publicador,
            ruta_estado=args.estado,
            equipo_override=args.equipo,
            obtener_ultima_orden_manual=db.ultima_orden_manual if db else None,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    ejecutar_bucle(
        almacen=almacen,
        es_lider=es_lider,
        publicador=publicador,
        ruta_estado=args.estado,
        intervalo_s=args.intervalo,
        equipo_override=args.equipo,
        evaluar=evaluar,
        obtener_ultima_orden_manual=db.ultima_orden_manual if db else None,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
