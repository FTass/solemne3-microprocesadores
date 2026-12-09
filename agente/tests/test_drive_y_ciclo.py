import json
from datetime import datetime, timedelta, timezone

import pandas as pd

from agente.agente import ejecutar_ciclo
from agente.drive_client import AlmacenAgente, ClienteDrive, ErrorDrive
from agente.informes import enviar_alerta_telegram, id_informe_determinista, nombre_archivo_informe


class DriveSimulado:
    """Simula el Web App de Google Apps Script en memoria con interruptor online/offline."""

    def __init__(self, api_key: str = "clave-secreta-test"):
        self.api_key = api_key
        self.online = True
        self.archivos: dict[str, str] = {}
        self.informes: dict[str, str] = {}
        self.llamadas: list[str] = []

    def post(self, url: str, payload: dict, timeout: float) -> dict:
        self.llamadas.append(payload.get("action", ""))
        if not self.online:
            raise ErrorDrive("sin internet")
        if payload.get("api_key") != self.api_key:
            raise ErrorDrive("No autorizado")
        action = payload["action"]
        if action == "read":
            name = payload["file"]
            if name not in self.archivos:
                return {"ok": True, "exists": False, "file": name, "content": None}
            return {"ok": True, "exists": True, "file": name, "content": self.archivos[name]}
        if action == "sync_batch":
            if payload.get("decision") is not None:
                self.archivos["decision.json"] = json.dumps(payload["decision"], ensure_ascii=False)
            if payload.get("memory_entries"):
                prev = {}
                if "memoria.jsonl" in self.archivos:
                    for ln in self.archivos["memoria.jsonl"].splitlines():
                        if ln.strip():
                            obj = json.loads(ln)
                            prev[obj["id"]] = obj
                for e in payload["memory_entries"]:
                    prev[e["id"]] = e
                self.archivos["memoria.jsonl"] = "\n".join(json.dumps(v) for v in prev.values()) + "\n"
            for rep in payload.get("reports", []):
                self.informes[rep["filename"]] = rep["content"]
            return {"ok": True}
        return {"ok": True}


def _lecturas_calientes(ahora: datetime, temp_base: float = 28.0) -> pd.DataFrame:
    filas = []
    ini = ahora - timedelta(seconds=120)
    for i in range(60):
        ts = ini + timedelta(seconds=i * 2)
        filas.append({"timestamp": ts.replace(tzinfo=None).isoformat(), "temp_C": round(temp_base + i * 0.005, 3)})
    return pd.DataFrame(filas)


def test_informe_id_determinista():
    dt1 = datetime(2026, 12, 1, 14, 15, 0, tzinfo=timezone.utc)
    dt2 = datetime(2026, 12, 1, 14, 55, 0, tzinfo=timezone.utc)
    assert id_informe_determinista("eq01", dt1) == "eq01-20261201T1400Z"
    assert id_informe_determinista("eq01", dt2) == "eq01-20261201T1400Z"
    assert nombre_archivo_informe("eq01", dt1) == "informe_eq01_20261201T1400Z.md"


def test_telegram_no_configurado_y_envio_ok_y_fallo(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert enviar_alerta_telegram("hola")["motivo"] == "telegram_no_configurado"

    captura = {}

    def post_ok(url, cuerpo, timeout):
        captura["url"] = url
        captura["cuerpo"] = cuerpo
        return {"ok": True, "result": {"message_id": 42}}

    res = enviar_alerta_telegram("alerta temp", token="tok123", chat_id="999", post_fn=post_ok)
    assert res["enviada"] is True
    assert res["message_id"] == 42
    assert "tok123" in captura["url"]
    assert captura["cuerpo"]["chat_id"] == "999"

    def post_fail(url, cuerpo, timeout):
        raise OSError("sin red")

    res_fail = enviar_alerta_telegram("alerta temp", token="tok123", chat_id="999", post_fn=post_fail)
    assert res_fail["enviada"] is False
    assert "error_red" in res_fail["motivo"]


def test_modo_offline_y_sincronizacion_posterior_caos_4(tmp_path):
    sim = DriveSimulado()
    cliente = ClienteDrive("https://script.google.com/macros/s/fake/exec", "clave-secreta-test", post_fn=sim.post)
    almacen = AlmacenAgente(cliente_remoto=cliente, cache_dir=tmp_path / "cache")

    # 1) Corte de Internet: el agente opera en caché local y encola pendientes
    sim.online = False
    ahora1 = datetime(2026, 12, 1, 10, 16, 0, tzinfo=timezone.utc)
    res1 = ejecutar_ciclo(
        lecturas_df=_lecturas_calientes(ahora1, temp_base=28.0),
        almacen=almacen,
        ahora=ahora1,
        enviar_telegram_fn=lambda msg: {"enviada": False, "motivo": "offline"},
        salida_dir=tmp_path / "salida",
    )
    assert res1["decision"]["accion"] == "encender"
    assert res1["guardado_drive"]["sincronizado"] is False
    assert res1["guardado_drive"]["modo_offline"] is True
    assert almacen.tiene_pendientes() is True
    assert (tmp_path / "cache" / "decision.json").exists()
    assert (tmp_path / "cache" / "informes" / "informe_eq07_20261201T1000Z.md").exists()

    # 2) Vuelve Internet: el siguiente ciclo sincroniza los pendientes previos y el ciclo actual
    sim.online = True
    ahora2 = datetime(2026, 12, 1, 10, 22, 0, tzinfo=timezone.utc)
    res2 = ejecutar_ciclo(
        lecturas_df=_lecturas_calientes(ahora2, temp_base=25.0),
        almacen=almacen,
        ahora=ahora2,
        enviar_telegram_fn=lambda msg: {"enviada": False, "motivo": "sin_alerta"},
    )
    assert res2["sync_pendientes_previos"]["sincronizado"] is True
    assert res2["sync_pendientes_previos"]["habia_pendientes"] is True
    assert res2["guardado_drive"]["sincronizado"] is True
    assert almacen.tiene_pendientes() is False
    assert "decision.json" in sim.archivos
    assert "memoria.jsonl" in sim.archivos
    assert "informe_eq07_20261201T1000Z.md" in sim.informes
    # Ambas decisiones (la offline y la online) están en Drive sin duplicarse
    lineas_mem = [json.loads(ln) for ln in sim.archivos["memoria.jsonl"].splitlines() if ln.strip()]
    ids_mem = [m["id"] for m in lineas_mem]
    assert "eq07-20261201T1016" in ids_mem
    assert "eq07-20261201T1022" in ids_mem
