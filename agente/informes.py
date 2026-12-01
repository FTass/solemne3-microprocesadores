"""Generación de informes automáticos con ID determinista y alertas por Telegram (opcional)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime
from typing import Callable

from agente.memoria import asegurar_utc, iso_utc


def id_informe_determinista(equipo: str, ahora: datetime) -> str:
    """ID determinista basado en equipo y hora UTC (ej. `eqXX-20261201T1000Z`)."""
    dt = asegurar_utc(ahora)
    return f"{equipo}-{dt:%Y%m%dT%H00Z}"


def nombre_archivo_informe(equipo: str, ahora: datetime) -> str:
    """Nombre determinista del archivo Markdown en `informes/`."""
    dt = asegurar_utc(ahora)
    return f"informe_{equipo}_{dt:%Y%m%dT%H00Z}.md"


def generar_informe_markdown(
    resultado: dict,
    politicas: dict,
    resumen_memoria: dict,
    ahora: datetime,
    estado_telegram: dict | None = None,
    modo_offline: bool = False,
) -> tuple[str, str, str]:
    """Construye el informe Markdown del ciclo.

    Devuelve `(informe_id, nombre_archivo, contenido_markdown)`.
    """
    dec = resultado["decision_json"]
    pred = dec["prediccion"]
    tend = resultado["tendencia"]
    alerta = resultado["alerta"]
    propuestas = resultado.get("propuestas", [])
    equipo = dec["equipo"]

    inf_id = id_informe_determinista(equipo, ahora)
    archivo = nombre_archivo_informe(equipo, ahora)
    unidad = pred.get("unidad") or politicas.get("unidad", "°C")

    tasa = resumen_memoria.get("tasa_acierto_pct")
    tasa_txt = f"{tasa:.2f} %" if isinstance(tasa, (int, float)) else "Sin evaluaciones aún"
    mae_txt = (
        f"{resumen_memoria['mae_evaluado']:.4f} {unidad}"
        if isinstance(resumen_memoria.get("mae_evaluado"), (int, float))
        else "N/A"
    )

    lineas = [
        f"# Informe del Agente — {inf_id}",
        "",
        f"- **ID determinista:** `{inf_id}`",
        f"- **Equipo:** `{equipo}`",
        f"- **Fecha/hora (UTC):** `{iso_utc(ahora)}`",
        f"- **Modo de operación:** `{dec['modo_operacion']}` (determinista, sin LLM)",
        f"- **Conectividad Drive:** `{'offline (en caché local)' if modo_offline else 'en línea'}`",
        "",
        "## 1. Observación y predicción",
        "",
        "| Campo | Valor |",
        "|---|---|",
        f"| Variable crítica | `{pred['variable']}` |",
        f"| Estado del modelo | `{pred['estado']}` (v{pred.get('model_version')}) |",
        f"| Valor actual | `{pred['valor_actual']} {unidad}` |",
        f"| Valor predicho ({pred['horizonte_s']} s) | `{pred['valor_predicho']} {unidad}` |",
        f"| Tendencia reciente | `{tend['pendiente_c_por_min']:+.4f} {unidad}/min` ({tend['n_lecturas']} lecturas) |",
        f"| Umbral encendido / apagado | `{politicas['reglas']['umbral_encender_c']} / {politicas['reglas']['umbral_apagar_c']} {unidad}` |",
        "",
        "## 2. Decisión y guardarraíles",
        "",
        f"- **ID decisión:** `{dec['id']}`",
        f"- **Actuador:** `{dec['actuador']}`",
        f"- **Acción propuesta:** `{dec['accion_propuesta'] or 'ninguna'}`",
        f"- **Acción aprobada:** `{dec['accion']}` (duración: `{dec['duracion_s']} s`, expira: `{dec['expira']}`)",
        f"- **Bloqueo por guardarraíl:** `{dec['bloqueada_por'] or 'ninguno'}`",
        f"- **Motivo:** {dec['motivo']}",
        "",
        "## 3. Alertas",
        "",
        f"- **Alerta requerida:** `{'sí' if alerta['requerida'] else 'no'}` (severidad: `{alerta['severidad']}`)",
        f"- **Alerta emitida:** `{'sí' if alerta['emitir'] else 'no'}`",
        f"- **Bloqueada por límite horario:** `{'sí' if alerta['bloqueada_por_limite'] else 'no'}`",
    ]
    if estado_telegram is not None:
        lineas.append(
            f"- **Notificación Telegram:** `{'enviada' if estado_telegram.get('enviada') else 'no enviada'}` "
            f"({estado_telegram.get('motivo', '')})"
        )

    lineas.extend(
        [
            "",
            "## 4. Desempeño acumulado (`memoria.jsonl`)",
            "",
            "| Métrica | Valor |",
            "|---|---|",
            f"| Registros totales | {resumen_memoria['total_registros']} |",
            f"| Decisiones evaluadas | {resumen_memoria['evaluadas']} |",
            f"| Aciertos | {resumen_memoria['aciertos']} |",
            f"| Errores | {resumen_memoria['errores']} |",
            f"| Tasa de acierto | {tasa_txt} |",
            f"| MAE en evaluaciones | {mae_txt} |",
        ]
    )

    if resumen_memoria.get("conteo_clasificacion"):
        lineas.append("")
        lineas.append(
            "Desglose: "
            + ", ".join(f"`{k}`={v}" for k, v in sorted(resumen_memoria["conteo_clasificacion"].items()))
        )

    lineas.extend(["", "## 5. Propuestas y notas operativas", ""])
    if propuestas:
        for p in propuestas:
            lineas.append(f"- {p}")
    else:
        lineas.append("- Sin propuestas pendientes. El agente no modifica firmware ni umbrales de nodos.")

    lineas.append("")
    return inf_id, archivo, "\n".join(lineas)


def _post_json(url: str, cuerpo: dict, timeout: float) -> dict:
    datos = json.dumps(cuerpo).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=datos,
        headers={"Content-Type": "application/json", "User-Agent": "solemne3-agente"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def enviar_alerta_telegram(
    mensaje: str,
    token: str | None = None,
    chat_id: str | None = None,
    timeout: float = 10.0,
    post_fn: Callable[[str, dict, float], dict] = _post_json,
) -> dict:
    """Envía una alerta por Telegram Bot API (opcional, bonificación +2 pts).

    Nunca lanza excepciones: si faltan credenciales o falla la red, informa el motivo
    y permite que el agente continúe normalmente.
    """
    tok = (token if token is not None else os.environ.get("TELEGRAM_BOT_TOKEN", "")).strip()
    cid = (chat_id if chat_id is not None else os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
    if not tok or not cid:
        return {"enviada": False, "motivo": "telegram_no_configurado"}

    url = f"https://api.telegram.org/bot{tok}/sendMessage"
    try:
        res = post_fn(url, {"chat_id": cid, "text": mensaje}, timeout)
    except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError) as exc:
        return {"enviada": False, "motivo": f"error_red:{type(exc).__name__}"}

    if isinstance(res, dict) and res.get("ok"):
        return {"enviada": True, "motivo": "ok", "message_id": res.get("result", {}).get("message_id")}
    return {"enviada": False, "motivo": f"rechazado:{res.get('description', 'desconocido') if isinstance(res, dict) else res}"}
