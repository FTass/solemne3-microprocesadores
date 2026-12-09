import asyncio
from pathlib import Path
import threading
from types import SimpleNamespace
import json

import pytest
from fastapi.testclient import TestClient

from backend.app import BrokerEventos, crear_app
from backend.database import BaseDatos
from backend.mqtt_client import ClienteMQTT


class MQTTPrueba:
    def __init__(self, publicar_ok=True):
        self.conectado = threading.Event()
        self.publicadas = []
        self.publicar_ok = publicar_ok
        self.conectado.set()

    def publicar_manual(self, orden):
        self.publicadas.append(orden)
        return self.publicar_ok


@pytest.fixture
def db(tmp_path):
    base = BaseDatos(tmp_path / "backend.sqlite")
    yield base
    base.cerrar()


def test_sqlite_guarda_lectura_sin_duplicar(db):
    mensaje = {
        "nodo": "n1",
        "seq": 10,
        "ts": "2026-12-08T22:00:00Z",
        "lecturas": {"temp_C": 25.5, "hum_pct": 50.0},
    }
    db.guardar_lectura("n1", mensaje)
    db.guardar_lectura("n1", mensaje)

    lecturas = db.lecturas(nodo="n1")
    assert len(lecturas) == 1
    assert lecturas[0]["temp_C"] == 25.5
    assert db.ultima_lectura("n1")["seq"] == 10


def test_validacion_lecturas_rechaza_rango():
    with pytest.raises(ValueError):
        ClienteMQTT._validar_lecturas({"temp_C": 99})


def test_mqtt_persiste_decision_y_lider(db):
    cliente = ClienteMQTT(db, equipo="eq07")
    decision = {"id": "eq07-20261208T2200", "accion": "encender", "motivo": "umbral"}
    lider = {
        "lider": "raspi",
        "prioridad": 100,
        "termino": 2,
        "seq": 7,
        "ts": "2026-12-08T22:00:00Z",
        "degradado": False,
        "motivos_degradado": [],
        "nodos": {"n1": "online", "n2": "online"},
    }

    cliente._al_recibir(None, None, SimpleNamespace(
        topic="micro/eq07/agente/decision",
        payload=json.dumps(decision).encode(),
    ))
    cliente._al_recibir(None, None, SimpleNamespace(
        topic="micro/eq07/cluster/lider",
        payload=json.dumps(lider).encode(),
    ))

    assert db.ultima_decision()["id"] == decision["id"]
    assert db.estado_cluster()["lider"] == "raspi"


def test_sse_entrega_eventos_desde_otro_hilo():
    async def verificar():
        eventos = BrokerEventos()
        suscripcion = eventos.suscribir()
        cola = await anext(suscripcion)
        hilo = threading.Thread(
            target=eventos.publicar,
            args=({"tipo": "lectura", "datos": {"temp_C": 24.5}},),
        )
        hilo.start()
        mensaje = await asyncio.wait_for(cola.get(), timeout=1)
        hilo.join()
        await suscripcion.aclose()
        assert mensaje["tipo"] == "lectura"
        assert mensaje["datos"]["temp_C"] == 24.5

    asyncio.run(verificar())


def test_api_lecturas_estados_y_orden_manual(tmp_path, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "token-de-prueba")
    mqtt = MQTTPrueba()
    app = crear_app(db_path=tmp_path / "api.sqlite", mqtt=mqtt)

    db = app.state.db
    db.guardar_lectura(
        "n1",
        {
            "nodo": "n1",
            "seq": 1,
            "ts": "2026-12-08T22:00:00Z",
            "lecturas": {"temp_C": 26.0, "hum_pct": 45.0},
        },
    )
    db.guardar_decision({
        "id": "decision-1",
        "accion": "encender",
        "motivo": "temperatura proyectada",
        "prediccion": {"valor_predicho": 27.8},
    })
    db.guardar_estado_nodo(
        "n1",
        {"nodo": "n1", "estado": "online", "ts": "2026-12-08T22:00:00Z"},
    )

    monkeypatch.setattr(
        "backend.app.registrar_prioridad_manual",
        lambda ruta, momento=None: None,
    )

    with TestClient(app) as cliente:
        rutas = cliente.get("/openapi.json").json()["paths"]
        assert {
            "/api/lecturas",
            "/api/estado",
            "/api/decisiones",
            "/api/actuador/{nombre}",
            "/api/stream",
            "/api/salud",
        } <= rutas.keys()

        respuesta = cliente.get("/api/salud")
        assert respuesta.status_code == 200
        assert respuesta.json()["estado"] == "ok"

        respuesta = cliente.get("/")
        assert respuesta.status_code == 200
        assert "Microclima" in respuesta.text

        respuesta = cliente.get("/api/lecturas?nodo=n1")
        assert respuesta.status_code == 200
        assert respuesta.json()["lecturas"][0]["temp_C"] == 26.0

        respuesta = cliente.get("/api/lecturas/n1/latest")
        assert respuesta.status_code == 200
        assert respuesta.json()["seq"] == 1

        respuesta = cliente.get("/api/estados/nodos")
        assert respuesta.status_code == 200
        assert respuesta.json()["estados"][0]["estado"] == "online"

        respuesta = cliente.get("/api/estado")
        assert respuesta.status_code == 200
        assert respuesta.json()["nodos"][0]["estado"] == "online"

        respuesta = cliente.get("/api/decisiones?limit=1")
        assert respuesta.status_code == 200
        assert respuesta.json()["decisiones"][0]["prediccion"]["valor_predicho"] == 27.8

        respuesta = cliente.post(
            "/api/actuador/led",
            headers={"Authorization": "Bearer token-de-prueba"},
            json={
                "accion": "encender",
                "duracion_s": 120,
                "motivo": "prueba",
            },
        )
        assert respuesta.status_code == 200
        orden = respuesta.json()["orden"]
        assert orden["origen"] == "manual"
        assert orden["actuador"] == "led"
        assert mqtt.publicadas == [orden]


def test_api_rechaza_orden_manual_invalida(tmp_path, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "token-de-prueba")
    mqtt = MQTTPrueba()
    app = crear_app(db_path=tmp_path / "api.sqlite", mqtt=mqtt)
    monkeypatch.setattr(
        "backend.app.registrar_prioridad_manual",
        lambda ruta, momento=None: None,
    )

    with TestClient(app) as cliente:
        respuesta = cliente.post(
            "/api/actuador/led",
            headers={"Authorization": "Bearer token-de-prueba"},
            json={
                "accion": "girar",
                "duracion_s": 120,
                "motivo": "prueba",
            },
        )
        assert respuesta.status_code == 422


def test_api_actuador_exige_token(tmp_path, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "token-de-prueba")
    app = crear_app(db_path=tmp_path / "api.sqlite", mqtt=MQTTPrueba())
    solicitud = {
        "accion": "apagar",
        "duracion_s": 10,
        "motivo": "prueba de autenticación",
    }

    with TestClient(app) as cliente:
        sin_token = cliente.post("/api/actuador/led", json=solicitud)
        token_invalido = cliente.post(
            "/api/actuador/led",
            headers={"Authorization": "Bearer incorrecto"},
            json=solicitud,
        )

    assert sin_token.status_code == 401
    assert token_invalido.status_code == 403


def test_orden_no_activa_prioridad_si_mqtt_falla(tmp_path, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "token-de-prueba")
    prioridad_registrada = []
    monkeypatch.setattr(
        "backend.app.registrar_prioridad_manual",
        lambda ruta, momento=None: prioridad_registrada.append(momento),
    )
    app = crear_app(
        db_path=tmp_path / "api.sqlite",
        mqtt=MQTTPrueba(publicar_ok=False),
    )

    with TestClient(app) as cliente:
        respuesta = cliente.post(
            "/api/actuador/led",
            headers={"Authorization": "Bearer token-de-prueba"},
            json={
                "accion": "encender",
                "duracion_s": 120,
                "motivo": "prueba sin broker",
            },
        )

    assert respuesta.status_code == 503
    assert prioridad_registrada == []
