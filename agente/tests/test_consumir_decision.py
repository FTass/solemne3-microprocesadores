import json
from datetime import datetime, timedelta, timezone

from agente.drive_client import AlmacenAgente
from agente.memoria import iso_utc
from puente.consumir_decision import (
    PublicadorLocal,
    procesar_decision_una_vez,
    registrar_orden_manual,
)


def _escribir_decision_cache(cache_dir, decision: dict) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "decision.json").write_text(json.dumps(decision, ensure_ascii=False), encoding="utf-8")


def _orden_valida(ahora: datetime, dec_id: str = "eqXX-20261201T1016", accion: str = "encender") -> dict:
    return {
        "id": dec_id,
        "actuador": "led",
        "accion": accion,
        "duracion_s": 120,
        "origen": "agente",
        "motivo": "sobretemperatura proyectada",
        "expira": iso_utc(ahora + timedelta(seconds=300)),
        "equipo": "eqXX",
        "modo_operacion": "reglas",
        "prediccion": {
            "estado": "ok",
            "valor_actual": 25.0,
            "valor_predicho": 27.8,
            "horizonte_s": 120,
        },
    }


def test_no_lider_no_publica(tmp_path):
    ahora = datetime(2026, 12, 1, 10, 16, 0, tzinfo=timezone.utc)
    almacen = AlmacenAgente(cliente_remoto=None, cache_dir=tmp_path / "cache")
    _escribir_decision_cache(tmp_path / "cache", _orden_valida(ahora))
    pub = PublicadorLocal()

    res = procesar_decision_una_vez(
        almacen=almacen,
        es_lider=lambda: False,
        publicador=pub,
        ruta_estado=tmp_path / "estado.json",
        ahora=ahora,
    )
    assert res == {"procesado": False, "motivo": "no_es_lider"}
    assert pub.mensajes == []


def test_lider_valida_publica_y_evita_duplicados(tmp_path):
    ahora = datetime(2026, 12, 1, 10, 16, 0, tzinfo=timezone.utc)
    almacen = AlmacenAgente(cliente_remoto=None, cache_dir=tmp_path / "cache")
    _escribir_decision_cache(tmp_path / "cache", _orden_valida(ahora))
    pub = PublicadorLocal(tmp_path / "pub.jsonl")
    estado = tmp_path / "estado.json"

    r1 = procesar_decision_una_vez(almacen, lambda: True, pub, ruta_estado=estado, ahora=ahora)
    assert r1["procesado"] is True
    assert r1["comando_publicado"] is True
    assert len(pub.mensajes) == 2
    assert pub.mensajes[0]["topic"] == "micro/eqXX/actuador/led/cmd"
    assert pub.mensajes[0]["qos"] == 1
    assert pub.mensajes[0]["retain"] is False
    assert pub.mensajes[1]["topic"] == "micro/eqXX/agente/decision"
    assert pub.mensajes[1]["payload"]["aplicada"] is True
    assert pub.mensajes[1]["payload"]["prediccion"]["valor_predicho"] == 27.8

    # Mismo id no se vuelve a publicar
    r2 = procesar_decision_una_vez(almacen, lambda: True, pub, ruta_estado=estado, ahora=ahora + timedelta(seconds=10))
    assert r2["procesado"] is False
    assert r2["motivo"] == "ya_procesada"
    assert len(pub.mensajes) == 2


def test_lider_rechaza_orden_vencida(tmp_path):
    ahora = datetime(2026, 12, 1, 10, 30, 0, tzinfo=timezone.utc)
    almacen = AlmacenAgente(cliente_remoto=None, cache_dir=tmp_path / "cache")
    vencida = _orden_valida(ahora - timedelta(minutes=10), dec_id="eqXX-vencida")
    _escribir_decision_cache(tmp_path / "cache", vencida)
    pub = PublicadorLocal()

    res = procesar_decision_una_vez(almacen, lambda: True, pub, ruta_estado=tmp_path / "estado.json", ahora=ahora)
    assert res["procesado"] is True
    assert res["comando_publicado"] is False
    assert res["validacion"] == "orden_vencida"
    # Solo se publica el evento informativo en agente/decision, nunca el cmd al actuador
    assert len(pub.mensajes) == 1
    assert pub.mensajes[0]["topic"] == "micro/eqXX/agente/decision"
    assert pub.mensajes[0]["payload"]["aplicada"] is False


def test_prioridad_orden_manual_10_minutos(tmp_path):
    ahora = datetime(2026, 12, 1, 10, 20, 0, tzinfo=timezone.utc)
    estado = tmp_path / "estado.json"
    registrar_orden_manual(estado, momento=ahora - timedelta(minutes=4))  # hace 4 min (< 10 min)

    almacen = AlmacenAgente(cliente_remoto=None, cache_dir=tmp_path / "cache")
    _escribir_decision_cache(tmp_path / "cache", _orden_valida(ahora, dec_id="eqXX-bloqueada-manual"))
    pub = PublicadorLocal()

    r1 = procesar_decision_una_vez(almacen, lambda: True, pub, ruta_estado=estado, ahora=ahora)
    assert r1["comando_publicado"] is False
    assert r1["validacion"].startswith("prioridad_orden_manual_activa")

    # 7 minutos después (ya pasaron 11 min desde la orden manual): ahora sí permite actuar
    despues = ahora + timedelta(minutes=7)
    _escribir_decision_cache(tmp_path / "cache", _orden_valida(despues, dec_id="eqXX-permitida-despues"))
    r2 = procesar_decision_una_vez(almacen, lambda: True, pub, ruta_estado=estado, ahora=despues)
    assert r2["comando_publicado"] is True
    assert r2["validacion"] == "ok"


def test_lider_rechaza_accion_prohibida_y_cooldown(tmp_path):
    ahora = datetime(2026, 12, 1, 11, 0, 0, tzinfo=timezone.utc)
    estado = tmp_path / "estado.json"
    almacen = AlmacenAgente(cliente_remoto=None, cache_dir=tmp_path / "cache")
    pub = PublicadorLocal()

    # Acción fuera de politicas.json
    prohibida = _orden_valida(ahora, dec_id="eqXX-prohibida", accion="reiniciar_firmware")
    _escribir_decision_cache(tmp_path / "cache", prohibida)
    r_bad = procesar_decision_una_vez(almacen, lambda: True, pub, ruta_estado=estado, ahora=ahora)
    assert r_bad["comando_publicado"] is False
    assert r_bad["validacion"].startswith("accion_no_permitida")

    # Primera orden válida pasa; segunda 60 s después se bloquea por cooldown en el líder
    _escribir_decision_cache(tmp_path / "cache", _orden_valida(ahora, dec_id="eqXX-ok-1"))
    r_ok = procesar_decision_una_vez(almacen, lambda: True, pub, ruta_estado=estado, ahora=ahora)
    assert r_ok["comando_publicado"] is True

    mas_tarde = ahora + timedelta(seconds=60)
    _escribir_decision_cache(tmp_path / "cache", _orden_valida(mas_tarde, dec_id="eqXX-ok-2"))
    r_cd = procesar_decision_una_vez(almacen, lambda: True, pub, ruta_estado=estado, ahora=mas_tarde)
    assert r_cd["comando_publicado"] is False
    assert r_cd["validacion"].startswith("cooldown_activo")
