"""Pruebas unitarias del clúster: elección de líder, failover, reincorporación, split-brain y modo degradado."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from agente.drive_client import AlmacenAgente
from agente.memoria import iso_utc
from puente.consumir_decision import PublicadorLocal, procesar_decision_una_vez
from puente.export_dataset import DestinoLocal, exportar_una_vez
from puente.lider import (
    MaquinaEstadoLider,
    crear_verificador_lider,
    es_lider_local,
    guardar_estado_lider,
)


def _ahora_utc(offset_s: int = 0) -> datetime:
    return datetime(2026, 12, 7, 15, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=offset_s)


def test_arranque_coordinado_y_latido_cada_5_segundos():
    raspi = MaquinaEstadoLider("raspi", prioridad=100, intervalo_latido_s=5.0, timeout_lider_s=15.0)
    pc = MaquinaEstadoLider("pc", prioridad=50, intervalo_latido_s=5.0, timeout_lider_s=15.0)

    raspi.al_conectar_broker(0.0)
    pc.al_conectar_broker(0.0)

    # Durante la espera inicial (< 6 s), ninguno asume todavía
    assert raspi.tick(5.0, _ahora_utc(5)) is None
    assert pc.tick(5.0, _ahora_utc(5)) is None
    assert not raspi.es_lider and not pc.es_lider

    # A los 6 s, raspi asume como líder y emite su primer latido
    latido1 = raspi.tick(6.0, _ahora_utc(6))
    assert latido1 is not None
    assert latido1["lider"] == "raspi"
    assert latido1["termino"] == 1
    assert latido1["seq"] == 1
    assert raspi.es_lider

    # El PC recibe el latido por el bridge y queda en respaldo
    assert pc.procesar_latido(latido1, 6.2, _ahora_utc(6)) is None
    assert pc.rol == "respaldo"
    assert pc.lider_actual == "raspi"
    assert not pc.es_lider

    # Antes de 5 s no se repite el latido; a los 5 s exactos emite el segundo
    assert raspi.tick(10.5, _ahora_utc(10)) is None
    latido2 = raspi.tick(11.0, _ahora_utc(11))
    assert latido2 is not None
    assert latido2["seq"] == 2
    assert latido2["lider"] == "raspi"


def test_failover_automatico_tras_15_segundos_sin_latido():
    raspi = MaquinaEstadoLider("raspi", prioridad=100, intervalo_latido_s=5.0, timeout_lider_s=15.0)
    pc = MaquinaEstadoLider("pc", prioridad=50, intervalo_latido_s=5.0, timeout_lider_s=15.0)

    raspi.al_conectar_broker(0.0)
    pc.al_conectar_broker(0.0)

    latido = raspi.tick(6.0, _ahora_utc(6))
    assert latido is not None
    pc.procesar_latido(latido, 6.0, _ahora_utc(6))

    # Duplicado QoS 1 del mismo latido NO debe reiniciar el temporizador de 15 s
    pc.procesar_latido(latido, 16.0, _ahora_utc(16))

    # A los 14,9 s desde el último latido real (t=20,9) sigue en respaldo
    assert pc.tick(20.9, _ahora_utc(20)) is None
    assert not pc.es_lider

    # A los 15,0 s sin latido (t=21,0) el respaldo asume automáticamente con término incrementado
    latido_pc = pc.tick(21.0, _ahora_utc(21))
    assert latido_pc is not None
    assert pc.es_lider
    assert latido_pc["lider"] == "pc"
    assert latido_pc["termino"] == 2


def test_reincorporacion_sin_split_brain():
    """Tras caer la Raspberry y asumir el PC, la Raspberry vuelve y queda como respaldo."""
    pc = MaquinaEstadoLider("pc", prioridad=50, intervalo_latido_s=5.0, timeout_lider_s=15.0)
    pc.al_conectar_broker(0.0)
    pc.termino = 1
    latido_pc = pc.tick(12.0, _ahora_utc(12))
    assert latido_pc is not None and pc.es_lider
    assert latido_pc["termino"] == 2

    # La Raspberry se reinicia y se conecta en t=13
    raspi = MaquinaEstadoLider("raspi", prioridad=100, intervalo_latido_s=5.0, timeout_lider_s=15.0)
    raspi.al_conectar_broker(13.0)
    # Recibe el latido retenido/fresco del PC
    assert raspi.procesar_latido(latido_pc, 13.1, _ahora_utc(13)) is None
    assert raspi.rol == "respaldo"
    assert raspi.lider_actual == "pc"
    assert not raspi.es_lider

    # Pasan varios ciclos con latidos del PC: nunca desplaza al líder sano
    for t in (17.0, 22.0, 27.0):
        lat = pc.tick(t, _ahora_utc(int(t)))
        assert lat is not None
        raspi.procesar_latido(lat, t + 0.1, _ahora_utc(int(t)))
        assert raspi.tick(t + 0.2, _ahora_utc(int(t))) is None
        assert pc.es_lider and not raspi.es_lider


def test_resolucion_split_brain_tras_particion_de_20_segundos():
    """Responde a la pregunta de defensa: si el bridge se corta 20 s y vuelve, no quedan dos líderes."""
    raspi = MaquinaEstadoLider("raspi", prioridad=100, intervalo_latido_s=5.0, timeout_lider_s=15.0)
    pc = MaquinaEstadoLider("pc", prioridad=50, intervalo_latido_s=5.0, timeout_lider_s=15.0)

    raspi.al_conectar_broker(0.0)
    pc.al_conectar_broker(0.0)
    lat_inicial = raspi.tick(6.0, _ahora_utc(6))
    assert lat_inicial is not None
    pc.procesar_latido(lat_inicial, 6.0, _ahora_utc(6))

    # Se corta el bridge durante 20 s (de t=6 a t=26): raspi sigue creyendo que es líder (termino=1)
    # y pc supera los 15 s en t=21 y asume como líder (termino=2).
    lat_raspi_aislado = raspi.tick(21.0, _ahora_utc(21))
    lat_pc_aislado = pc.tick(21.0, _ahora_utc(21))
    assert lat_raspi_aislado is not None and lat_pc_aislado is not None
    assert raspi.es_lider and pc.es_lider
    assert lat_raspi_aislado["termino"] == 1
    assert lat_pc_aislado["termino"] == 2

    # Vuelve el bridge en t=26: ambos reciben el latido del otro
    resp_raspi = raspi.procesar_latido(lat_pc_aislado, 26.0, _ahora_utc(26))
    resp_pc = pc.procesar_latido(lat_raspi_aislado, 26.0, _ahora_utc(26))

    # Como pc tiene termino=2 > termino=1 de raspi, raspi cede inmediatamente y pc reafirma
    assert resp_raspi is None
    assert not raspi.es_lider
    assert raspi.rol == "respaldo"
    assert raspi.lider_actual == "pc"
    assert resp_pc is not None and resp_pc["lider"] == "pc"
    assert pc.es_lider


def test_desempate_por_prioridad_a_igual_termino():
    """Si ambos asumen con el mismo término simultáneamente, gana mayor prioridad (raspi > pc)."""
    raspi = MaquinaEstadoLider("raspi", prioridad=100, espera_inicial_s=5.0)
    pc = MaquinaEstadoLider("pc", prioridad=50, espera_inicial_s=5.0)
    raspi.al_conectar_broker(0.0)
    pc.al_conectar_broker(0.0)

    lat_raspi = raspi.tick(5.0, _ahora_utc(5))
    lat_pc = pc.tick(5.0, _ahora_utc(5))
    assert lat_raspi is not None and lat_pc is not None
    assert lat_raspi["termino"] == lat_pc["termino"] == 1

    resp_raspi = raspi.procesar_latido(lat_pc, 5.5, _ahora_utc(5))
    resp_pc = pc.procesar_latido(lat_raspi, 5.5, _ahora_utc(5))

    assert raspi.es_lider and resp_raspi is not None
    assert not pc.es_lider and pc.rol == "respaldo" and resp_pc is None


def test_renuncia_ordenada_y_desconexion_de_broker():
    raspi = MaquinaEstadoLider("raspi", prioridad=100)
    pc = MaquinaEstadoLider("pc", prioridad=50)
    raspi.al_conectar_broker(0.0)
    pc.al_conectar_broker(0.0)

    lat = raspi.tick(6.0, _ahora_utc(6))
    assert lat is not None
    pc.procesar_latido(lat, 6.0, _ahora_utc(6))

    # Renuncia ordenada de raspi -> pc asume en ~1,5 s sin esperar los 15 s
    renuncia = raspi.renunciar(_ahora_utc(10))
    assert renuncia is not None and renuncia["lider"] is None
    assert not raspi.es_lider
    pc.procesar_latido(renuncia, 10.0, _ahora_utc(10))
    assert pc.tick(11.0, _ahora_utc(11)) is None
    lat_pc = pc.tick(11.6, _ahora_utc(11))
    assert lat_pc is not None and pc.es_lider

    # Si pc pierde su broker local, deja de ser líder de inmediato y entra en modo degradado
    pc.al_desconectar_broker(15.0)
    assert not pc.es_lider
    assert pc.rol == "sin_broker"
    assert "sin_broker" in pc.motivos_degradado(15.0)


def test_modo_degradado_por_perdida_de_nodo_y_recuperacion():
    raspi = MaquinaEstadoLider("raspi", prioridad=100, nodos_esperados=["n1", "n2"], gracia_nodos_s=15.0)
    raspi.al_conectar_broker(0.0)
    raspi.procesar_estado_nodo("n1", {"estado": "online"}, 1.0)
    raspi.procesar_estado_nodo("n2", {"estado": "online"}, 1.0)

    lat_normal = raspi.tick(6.0, _ahora_utc(6))
    assert lat_normal is not None
    assert lat_normal["degradado"] is False
    assert lat_normal["motivos_degradado"] == []
    assert lat_normal["nodos"] == {"n1": "online", "n2": "online"}

    # Cae el nodo n2 (por ejemplo, USB desconectado o Last Will)
    raspi.procesar_estado_nodo("n2", {"estado": "offline", "motivo": "puente_caido"}, 8.0)
    lat_deg = raspi.tick(8.0, _ahora_utc(8))
    assert lat_deg is not None
    assert lat_deg["degradado"] is True
    assert "nodo_n2_offline" in lat_deg["motivos_degradado"]
    assert lat_deg["nodos"]["n2"] == "offline"

    # Vuelve el nodo n2 -> se recupera estado normal
    raspi.procesar_estado_nodo("n2", {"estado": "online"}, 10.0)
    lat_ok = raspi.tick(10.0, _ahora_utc(10))
    assert lat_ok is not None
    assert lat_ok["degradado"] is False
    assert lat_ok["motivos_degradado"] == []


def test_estado_lider_local_e_integracion_exportador_y_consumidor(tmp_path, monkeypatch):
    monkeypatch.delenv("PUENTE_ES_LIDER", raising=False)
    ruta_lider = tmp_path / "estado_lider.json"
    ahora = _ahora_utc(0)

    # Sin archivo de estado y sin PUENTE_ES_LIDER -> no es líder
    verificador = crear_verificador_lider(ruta_lider, max_edad_s=15.0)
    assert verificador() is False

    # Estado de respaldo -> no exporta ni consume decisiones
    guardar_estado_lider(
        ruta_lider,
        {
            "maquina_id": "pc",
            "rol": "respaldo",
            "es_lider": False,
            "broker_conectado": True,
            "actualizado_epoch": ahora.timestamp(),
        },
    )
    assert es_lider_local(ruta_lider, max_edad_s=15.0, ahora_epoch=ahora.timestamp() + 2) is False

    # Estado de líder fresco -> sí es líder, pero si envejece > 15 s vuelve a False por seguridad
    guardar_estado_lider(
        ruta_lider,
        {
            "maquina_id": "pc",
            "rol": "lider",
            "es_lider": True,
            "broker_conectado": True,
            "actualizado_epoch": ahora.timestamp(),
        },
    )
    assert es_lider_local(ruta_lider, max_edad_s=15.0, ahora_epoch=ahora.timestamp() + 5) is True
    assert es_lider_local(ruta_lider, max_edad_s=15.0, ahora_epoch=ahora.timestamp() + 20) is False

    # Integración real con exportar_una_vez y procesar_decision_una_vez usando el archivo de estado
    guardar_estado_lider(
        ruta_lider,
        {
            "maquina_id": "pc",
            "rol": "lider",
            "es_lider": True,
            "broker_conectado": True,
            "actualizado_epoch": datetime.now(timezone.utc).timestamp(),
        },
    )

    class _FuenteSimple:
        def lecturas_desde(self, desde):
            return [
                {
                    "timestamp": "2026-12-07T15:00:00",
                    "temp_C": 25.0,
                    "hum_pct": 50.0,
                    "luz_lux": 200.0,
                    "dist_cm": 40.0,
                    "bpm": 75.0,
                    "movimiento": 0,
                }
            ]

    res_exp = exportar_una_vez(
        _FuenteSimple(),
        verificador,
        DestinoLocal(tmp_path / "hf"),
        tmp_path / "estado_exp.json",
    )
    assert res_exp["exportado"] is True

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / "decision.json").write_text(
        json.dumps(
            {
                "id": "eq07-20261207T1500",
                "actuador": "led",
                "accion": "encender",
                "duracion_s": 60,
                "origen": "agente",
                "motivo": "prueba cluster",
                "expira": iso_utc(ahora + timedelta(minutes=5)),
                "equipo": "eq07",
                "modo_operacion": "reglas",
            }
        ),
        encoding="utf-8",
    )
    pub = PublicadorLocal()
    res_dec = procesar_decision_una_vez(
        almacen=AlmacenAgente(cliente_remoto=None, cache_dir=cache_dir),
        es_lider=verificador,
        publicador=pub,
        ruta_estado=tmp_path / "estado_dec.json",
        ahora=ahora,
    )
    assert res_dec["procesado"] is True
    assert res_dec["comando_publicado"] is True


def test_generador_de_bridge_desde_env(tmp_path):
    """Verifica que broker/configurar_bridge.sh genera un bridge.conf válido sin filtrar claves por stdout."""
    repo = Path(__file__).resolve().parents[2]
    env_file = tmp_path / ".env"
    env_file.write_text(
        "EQUIPO_ID=eq07\nBRIDGE_REMOTE_HOST=192.168.1.50\nMQTT_PASS_BRIDGE=clave_super_secreta_123\n",
        encoding="utf-8",
    )
    salida = tmp_path / "bridge.conf"
    proc = subprocess.run(
        [
            str(repo / "broker" / "configurar_bridge.sh"),
            "--env",
            str(env_file),
            "--salida",
            str(salida),
            "--maquina",
            "pc",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "clave_super_secreta_123" not in proc.stdout
    assert "clave_super_secreta_123" not in proc.stderr
    contenido = salida.read_text(encoding="utf-8")
    assert "address 192.168.1.50:8883" in contenido
    assert "topic micro/eq07/# both 1" in contenido
    assert "remote_username bridge" in contenido
    assert "remote_password clave_super_secreta_123" in contenido
    assert "try_private true" in contenido
    assert "notifications false" in contenido
    assert "bridge_cafile certs/ca.crt" in contenido
