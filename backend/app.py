from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import tempfile
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.database import BaseDatos, utc_now
from backend.mqtt_client import ClienteMQTT, cargar_env


FORMATO_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,40}$")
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


def registrar_prioridad_manual(ruta: str | Path, momento: datetime) -> None:
    """Actualiza el mismo estado que consume puente/consumir_decision.py."""
    destino = Path(ruta)
    destino.parent.mkdir(parents=True, exist_ok=True)
    if destino.exists():
        try:
            estado = json.loads(destino.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            estado = {}
    else:
        estado = {}
    estado.setdefault("ids_procesados", [])
    estado.setdefault("ejecuciones", [])
    estado["ultima_orden_manual"] = momento.strftime("%Y-%m-%dT%H:%M:%SZ")

    fd, temporal = tempfile.mkstemp(dir=destino.parent, prefix=".tmp_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as archivo:
            json.dump(estado, archivo, ensure_ascii=False, indent=2)
        os.replace(temporal, destino)
    except BaseException:
        Path(temporal).unlink(missing_ok=True)
        raise


def crear_app(db_path: str | Path | None = None, mqtt: ClienteMQTT | None = None) -> FastAPI:
    cargar_env(Path(__file__).resolve().parent.parent / ".env")
    equipo = os.environ.get("EQUIPO_ID", "eq07")
    api_token = os.environ.get("API_TOKEN", "").strip()
    db = BaseDatos(db_path or os.environ.get("BACKEND_DB", "backend/datos/backend.sqlite"))
    eventos = BrokerEventos()
    cliente_mqtt = mqtt or ClienteMQTT(db=db, equipo=equipo, on_event=eventos.publicar)

    app = FastAPI(
        title="Backend IoT - Solemne 3",
        version="1.0.0",
        description="API REST y suscripción MQTT para lecturas, estados y órdenes manuales.",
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
    app.state._mqtt_propietario = mqtt is None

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

    @app.on_event("startup")
    async def startup() -> None:
        if app.state._mqtt_propietario:
            cliente_mqtt.iniciar()

    @app.on_event("shutdown")
    async def shutdown() -> None:
        if app.state._mqtt_propietario:
            cliente_mqtt.detener()
        db.cerrar()

    @app.get("/health", include_in_schema=False)
    @app.get("/api/salud")
    def health():
        return {
            "estado": "ok",
            "equipo": equipo,
            "mqtt_conectado": cliente_mqtt.conectado.is_set(),
            "timestamp": utc_now(),
        }

    @app.get("/api/estado")
    def estado():
        return {
            "mqtt_conectado": cliente_mqtt.conectado.is_set(),
            "nodos": db.estados_nodos(),
            "actuadores": db.estados_actuadores(),
            "cluster": db.estado_cluster(),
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
        return {
            "lecturas": db.lecturas(nodo=nodo, desde=desde, hasta=hasta, limit=limit),
            "n": min(limit, 5000),
        }

    @app.get("/api/lecturas/{nodo}/latest")
    def ultima_lectura(nodo: str):
        resultado = db.ultima_lectura(nodo)
        if resultado is None:
            raise HTTPException(status_code=404, detail=f"No hay lecturas para el nodo {nodo}")
        return resultado

    @app.get("/api/estados/nodos")
    def estados_nodos():
        return {"estados": db.estados_nodos()}

    @app.get("/api/estados/actuadores")
    def estados_actuadores():
        return {"actuadores": db.estados_actuadores()}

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
        registrar_prioridad_manual(
            Path("puente/estado_decision.json"),
            momento=ahora,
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
            yield ": connected\n\n"
            async for cola in eventos.suscribir():
                while True:
                    evento = await cola.get()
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
