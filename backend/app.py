from __future__ import annotations

import asyncio
import hmac
import json
import os
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.database import BaseDatos, utc_now
from backend.mqtt_client import ClienteMQTT
from puente.configuracion import cargar_env
from puente.ordenes import FORMATO_ID, leer_fecha


BEARER = HTTPBearer(auto_error=False)


class OrdenManual(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accion: str = Field(description="encender o apagar")
    duracion_s: int = Field(ge=10, le=300)
    motivo: str = Field(min_length=1, max_length=200)

    @field_validator("accion")
    @classmethod
    def validar_accion(cls, valor: str) -> str:
        if valor not in {"encender", "apagar"}:
            raise ValueError("accion debe ser encender o apagar")
        return valor


class BrokerEventos:
    def __init__(self):
        self._colas: dict[asyncio.Queue, asyncio.AbstractEventLoop] = {}
        self._lock = threading.Lock()

    def publicar(self, evento: dict) -> None:
        with self._lock:
            suscriptores = list(self._colas.items())
        for cola, loop in suscriptores:
            if loop.is_closed():
                continue
            loop.call_soon_threadsafe(self._encolar, cola, evento)

    @staticmethod
    def _encolar(cola: asyncio.Queue, evento: dict) -> None:
        try:
            cola.put_nowait(evento)
        except asyncio.QueueFull:
            pass

    async def suscribir(self):
        cola: asyncio.Queue = asyncio.Queue(maxsize=100)
        with self._lock:
            self._colas[cola] = asyncio.get_running_loop()
        try:
            yield cola
        finally:
            with self._lock:
                self._colas.pop(cola, None)


def _parsear_id_manual(equipo: str) -> str:
    sufijo = uuid.uuid4().hex[:8]
    return f"{equipo}-manual-{datetime.now(timezone.utc):%Y%m%dT%H%M}-{sufijo}"


def crear_app(db_path: str | Path | None = None, mqtt: ClienteMQTT | None = None) -> FastAPI:
    cargar_env()
    equipo = os.environ.get("EQUIPO_ID", "eq07")
    simulacion = os.environ.get("EQ07_SIMULACION") == "1"
    presentacion = not simulacion and os.environ.get("EQ07_PRESENTACION") == "1"
    api_token = os.environ.get("API_TOKEN", "").strip()
    db = BaseDatos(db_path or os.environ.get("BACKEND_DB", "backend/datos/backend.sqlite"))
    eventos = BrokerEventos()
    cliente_mqtt = mqtt or ClienteMQTT(db=db, equipo=equipo, on_event=eventos.publicar)

    @asynccontextmanager
    async def lifespan(app):
        if mqtt is None:
            cliente_mqtt.iniciar()
        try:
            yield
        finally:
            if mqtt is None:
                cliente_mqtt.detener()
            db.cerrar()

    app = FastAPI(
        title="Backend IoT - Solemne 3",
        version="1.0.0",
        description="API REST y suscripción MQTT para lecturas, estados y órdenes manuales.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )
    app.state.db = db
    app.state.mqtt = cliente_mqtt
    app.state.equipo = equipo
    app.state.eventos = eventos

    def validar_api_token(
        credentials: HTTPAuthorizationCredentials | None = Depends(BEARER),
    ) -> None:
        if not api_token:
            raise HTTPException(status_code=503, detail="API_TOKEN no está configurado")
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise HTTPException(
                status_code=401,
                detail="Se requiere un token de acceso",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not hmac.compare_digest(credentials.credentials, api_token):
            raise HTTPException(status_code=403, detail="Token de acceso inválido")

    def usa_simulacion(nodo: str | None) -> bool:
        return simulacion or (presentacion and nodo == "n2")

    def obtener_nodos():
        nodos = [nodo for nodo in db.estados_nodos() if bool(nodo["simulado"]) == usa_simulacion(nodo["nodo"])]
        for nodo in nodos:
            filas = db.lecturas(nodo=nodo["nodo"], limit=1, simulado=bool(nodo["simulado"]))
            if not filas and not nodo["ts"]:
                continue
            ts = leer_fecha(filas[0]["ts"] if filas else nodo["ts"])
            estado_ts = leer_fecha(nodo["ts"] or nodo["actualizado_ts"])
            fresco = ts and datetime.now(timezone.utc) - ts < timedelta(seconds=20)
            if fresco and estado_ts and ts > estado_ts:
                nodo.update(estado="online", motivo=None)
            elif not fresco and nodo["estado"] == "online":
                nodo.update(estado="offline", motivo="telemetria_desactualizada")
        return nodos

    def obtener_actuadores():
        return [item for item in db.estados_actuadores() if bool(item["simulado"]) == simulacion]

    @app.get("/health", include_in_schema=False)
    @app.get("/api/salud")
    def health():
        sqlite_ok = db.disponible()
        return {
            "estado": "ok" if sqlite_ok else "degradado",
            "equipo": equipo,
            "mqtt_conectado": cliente_mqtt.conectado.is_set(),
            "sqlite_disponible": sqlite_ok,
            "timestamp": utc_now(),
        }

    @app.get("/api/estado")
    def estado():
        decision = db.ultima_decision()
        cluster = db.estado_cluster()
        if cluster:
            ts = leer_fecha(cluster["ts"])
            if ts is None or datetime.now(timezone.utc) - ts >= timedelta(seconds=15):
                cluster["lider"] = None
                cluster["degradado"] = True
                cluster["motivos_degradado"].append("latido_lider_vencido")
        return {
            "mqtt_conectado": cliente_mqtt.conectado.is_set(),
            "nodos": obtener_nodos(),
            "actuadores": obtener_actuadores(),
            "cluster": cluster,
            "prediccion": decision.get("prediccion") if decision else None,
            "ultima_decision": decision,
            "simulacion": simulacion,
            "presentacion": presentacion,
        }

    @app.get("/api/decisiones")
    def decisiones(limit: int = Query(default=100, ge=1, le=500)):
        return {"decisiones": db.decisiones(limit)}

    @app.get("/api/lecturas")
    def lecturas(
        nodo: str | None = None,
        desde: str | None = None,
        hasta: str | None = None,
        limit: int = Query(default=100, ge=1, le=5000),
    ):
        def normalizar_fecha(fecha):
            if fecha is None:
                return None
            utc = leer_fecha(fecha if len(fecha) != 10 else f"{fecha}T00:00:00Z")
            if utc is None:
                raise HTTPException(status_code=422, detail="Usa una fecha ISO 8601 con zona horaria")
            return utc.strftime("%Y-%m-%dT%H:%M:%SZ")

        filas = db.lecturas(
            nodo=nodo, desde=normalizar_fecha(desde), hasta=normalizar_fecha(hasta),
            limit=limit, simulado=None if presentacion and nodo is None else usa_simulacion(nodo),
        )
        return {
            "lecturas": filas,
            "n": len(filas),
        }

    @app.get("/api/lecturas/{nodo}/latest")
    def ultima_lectura(nodo: str):
        filas = db.lecturas(nodo=nodo, limit=1, simulado=usa_simulacion(nodo))
        if not filas:
            raise HTTPException(status_code=404, detail=f"No hay lecturas para el nodo {nodo}")
        return filas[0]

    @app.get("/api/estados/nodos")
    def estados_nodos():
        return {"estados": obtener_nodos()}

    @app.get("/api/estados/actuadores")
    def estados_actuadores():
        return {"actuadores": obtener_actuadores()}

    @app.get("/api/agente/decision/latest")
    def ultima_decision():
        resultado = db.ultima_decision()
        if resultado is None:
            raise HTTPException(status_code=404, detail="No hay decisiones del agente")
        return resultado

    @app.get("/api/cluster/lider")
    def estado_cluster():
        resultado = db.estado_cluster()
        if resultado is None:
            raise HTTPException(status_code=404, detail="Todavía no se recibió el estado del líder")
        return resultado

    def publicar_orden_manual(nombre: str, solicitud: OrdenManual):
        if nombre != "led":
            raise HTTPException(status_code=404, detail=f"Actuador desconocido: {nombre}")
        ahora = datetime.now(timezone.utc)
        expira = ahora + timedelta(seconds=300)
        orden = {
            "id": _parsear_id_manual(equipo),
            "actuador": nombre,
            "accion": solicitud.accion,
            "duracion_s": solicitud.duracion_s,
            "origen": "manual",
            "motivo": solicitud.motivo,
            "expira": expira.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if not FORMATO_ID.match(orden["id"]):
            raise HTTPException(status_code=400, detail="ID de orden inválido")

        publicado = cliente_mqtt.publicar_manual(orden)
        db.guardar_orden_manual(orden, publicado=publicado)
        if not publicado:
            raise HTTPException(
                status_code=503,
                detail="La orden se registró, pero el backend no está conectado al broker",
            )
        eventos.publicar({"tipo": "orden_manual", "datos": orden})
        return {"orden": orden, "publicada": True}

    @app.post("/api/actuador/{nombre}")
    def crear_orden_actuador(
        nombre: str,
        solicitud: OrdenManual,
        _: None = Depends(validar_api_token),
    ):
        return publicar_orden_manual(nombre, solicitud)

    @app.post("/api/actuador/led/prueba", status_code=202)
    def probar_led(_: None = Depends(validar_api_token)):
        if not any(nodo["nodo"] == "n1" and nodo["estado"] == "online" for nodo in obtener_nodos()):
            raise HTTPException(status_code=503, detail="El nodo n1 no está en línea")
        led = next((item for item in obtener_actuadores() if item["actuador"] == "led"), None)
        ahora = datetime.now(timezone.utc)
        ts = leer_fecha(led["ts"]) if led else None
        if ts is None or ahora - ts >= timedelta(seconds=30):
            raise HTTPException(status_code=503, detail="El LED aún no confirma su estado")
        if led["estado"] != "apagado" or led["orden_id"] == "modo_seguro":
            raise HTTPException(status_code=409, detail="Espera a que termine la señal del LED o se recupere la conexión")
        solicitud = {
            "id": f"{equipo}-prueba-{uuid.uuid4().hex[:12]}",
            "expira": (ahora + timedelta(seconds=8)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if not cliente_mqtt.publicar_prueba_led(solicitud):
            raise HTTPException(status_code=503, detail="No se pudo enviar la prueba al broker")
        return solicitud

    @app.post("/api/ordenes/manual", include_in_schema=False)
    def crear_orden_manual(
        solicitud: OrdenManual,
        _: None = Depends(validar_api_token),
    ):
        return publicar_orden_manual("led", solicitud)

    @app.get("/api/eventos", include_in_schema=False)
    @app.get("/api/stream")
    async def stream_eventos():
        async def generar():
            async for cola in eventos.suscribir():
                yield ": connected\n\n"
                while True:
                    try:
                        evento = await asyncio.wait_for(cola.get(), timeout=15)
                    except TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    yield f"event: {evento['tipo']}\n"
                    yield f"data: {json.dumps(evento['datos'], ensure_ascii=False)}\n\n"

        return StreamingResponse(
            generar(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    app.mount(
        "/",
        StaticFiles(
            directory=Path(__file__).resolve().parent.parent / "frontend",
            html=True,
        ),
        name="frontend",
    )

    return app


app = crear_app()
