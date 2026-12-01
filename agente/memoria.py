"""Gestión de memoria del agente (`memoria.jsonl`), evaluación de aciertos/errores y ventanas de guardarraíles."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

import pandas as pd


def asegurar_utc(dt: datetime) -> datetime:
    """Devuelve un datetime aware en UTC (asume UTC si viene naive)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_utc(dt: datetime) -> str:
    """Formatea un datetime en ISO-8601 UTC con sufijo Z."""
    return asegurar_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def parsear_iso(texto: str | None) -> datetime | None:
    """Parsea timestamps ISO-8601 (con o sin Z / zona horaria) a datetime UTC."""
    if not texto:
        return None
    s = str(texto).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return asegurar_utc(dt)


def parsear_memoria_jsonl(texto: str) -> list[dict]:
    """Convierte el contenido de `memoria.jsonl` en una lista de diccionarios válidos."""
    entradas: list[dict] = []
    for linea in texto.splitlines():
        linea = linea.strip()
        if not linea:
            continue
        try:
            obj = json.loads(linea)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            entradas.append(obj)
    return entradas


def serializar_memoria_jsonl(entradas: Iterable[dict]) -> str:
    """Serializa entradas a formato JSONL (una línea JSON por registro)."""
    lineas = [json.dumps(e, ensure_ascii=False) for e in entradas]
    return ("\n".join(lineas) + "\n") if lineas else ""


def leer_memoria_archivo(ruta: str | Path) -> list[dict]:
    p = Path(ruta)
    if not p.exists():
        return []
    return parsear_memoria_jsonl(p.read_text(encoding="utf-8"))


def escribir_memoria_archivo(ruta: str | Path, entradas: Iterable[dict]) -> None:
    p = Path(ruta)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(serializar_memoria_jsonl(entradas), encoding="utf-8")


def combinar_memoria(base: list[dict], nuevas: list[dict]) -> list[dict]:
    """Combina entradas deduplicando/actualizando por `id` manteniendo el orden."""
    resultado = [dict(e) for e in base]
    indices: dict[str, int] = {}
    for idx, item in enumerate(resultado):
        if item.get("id"):
            indices[str(item["id"])] = idx

    for item in nuevas:
        item_copia = dict(item)
        item_id = item_copia.get("id")
        if item_id and str(item_id) in indices:
            resultado[indices[str(item_id)]] = item_copia
        else:
            if item_id:
                indices[str(item_id)] = len(resultado)
            resultado.append(item_copia)
    return resultado


def _ts_lecturas_utc(df: pd.DataFrame) -> pd.Series:
    ts = pd.to_datetime(df["timestamp"], errors="coerce")
    if ts.dt.tz is None:
        return ts.dt.tz_localize("UTC")
    return ts.dt.tz_convert("UTC")


def evaluar_memoria(
    entradas: list[dict],
    lecturas_df: pd.DataFrame,
    politicas: dict,
    ahora: datetime,
    ventana_busqueda_s: int = 40,
) -> tuple[list[dict], list[dict]]:
    """Evalúa decisiones pasadas cuyo horizonte temporal ya ocurrió y registra aciertos/errores.

    Devuelve `(todas_las_entradas, entradas_recien_evaluadas)`.
    """
    ahora_utc = asegurar_utc(ahora)
    var = politicas["variable_critica"]
    umbral = float(politicas["reglas"]["umbral_encender_c"])
    tolerancia = float(politicas["reglas"].get("tolerancia_acierto_c", 0.5))

    actualizadas = [dict(e) for e in entradas]
    modificadas: list[dict] = []

    if lecturas_df.empty or "timestamp" not in lecturas_df.columns or var not in lecturas_df.columns:
        return actualizadas, modificadas

    df = lecturas_df[["timestamp", var]].copy()
    df["ts_utc"] = _ts_lecturas_utc(df)
    df[var] = pd.to_numeric(df[var], errors="coerce")
    df = df.dropna(subset=["ts_utc", var])
    if df.empty:
        return actualizadas, modificadas

    for entrada in actualizadas:
        if entrada.get("evaluacion") is not None:
            continue
        if entrada.get("estado_modelo") != "ok":
            continue
        valor_predicho = entrada.get("valor_predicho")
        ts_obj = parsear_iso(entrada.get("timestamp_objetivo"))
        if valor_predicho is None or ts_obj is None:
            continue
        if ts_obj > ahora_utc:
            continue

        ini = pd.Timestamp(ts_obj - timedelta(seconds=ventana_busqueda_s))
        fin = pd.Timestamp(ts_obj + timedelta(seconds=ventana_busqueda_s))
        cercanas = df[(df["ts_utc"] >= ini) & (df["ts_utc"] <= fin)]
        if cercanas.empty:
            continue

        valor_real = float(cercanas[var].mean())
        if not math.isfinite(valor_real):
            continue
        error_abs = abs(valor_real - float(valor_predicho))
        predijo_alerta = entrada.get("accion_propuesta") == "encender"
        ocurrio_umbral = valor_real >= umbral

        if predijo_alerta and ocurrio_umbral:
            clasificacion = "verdadero_positivo"
            acierto_decision = True
        elif not predijo_alerta and not ocurrio_umbral:
            clasificacion = "verdadero_negativo"
            acierto_decision = True
        elif predijo_alerta and not ocurrio_umbral:
            clasificacion = "falso_positivo"
            acierto_decision = False
        else:
            clasificacion = "falso_negativo"
            acierto_decision = False

        acierto_numerico = error_abs <= tolerancia
        acierto = bool(acierto_decision and acierto_numerico)

        entrada["evaluacion"] = {
            "evaluado_en": iso_utc(ahora_utc),
            "valor_real": round(valor_real, 4),
            "error_abs": round(error_abs, 4),
            "umbral_c": umbral,
            "tolerancia_c": tolerancia,
            "clasificacion": clasificacion,
            "acierto_decision": acierto_decision,
            "acierto_prediccion": acierto_numerico,
            "acierto": acierto,
        }
        modificadas.append(entrada)

    return actualizadas, modificadas


def acciones_ultima_hora(entradas: list[dict], ahora: datetime) -> int:
    """Cuenta cuántas acciones físicas fueron ejecutadas en los últimos 60 minutos."""
    ahora_utc = asegurar_utc(ahora)
    limite = ahora_utc - timedelta(hours=1)
    total = 0
    for e in entradas:
        if not e.get("accion_ejecutada"):
            continue
        ts = parsear_iso(e.get("timestamp"))
        if ts is not None and limite <= ts <= ahora_utc:
            total += 1
    return total


def segundos_desde_ultima_accion(entradas: list[dict], ahora: datetime) -> float | None:
    """Devuelve segundos transcurridos desde la última acción física ejecutada, o None si no hay."""
    ahora_utc = asegurar_utc(ahora)
    ultimo: datetime | None = None
    for e in entradas:
        if not e.get("accion_ejecutada"):
            continue
        ts = parsear_iso(e.get("timestamp"))
        if ts is not None and ts <= ahora_utc:
            if ultimo is None or ts > ultimo:
                ultimo = ts
    if ultimo is None:
        return None
    return (ahora_utc - ultimo).total_seconds()


def alertas_ultima_hora(entradas: list[dict], ahora: datetime) -> int:
    """Cuenta cuántas alertas fueron emitidas en los últimos 60 minutos."""
    ahora_utc = asegurar_utc(ahora)
    limite = ahora_utc - timedelta(hours=1)
    total = 0
    for e in entradas:
        if not e.get("alerta_enviada"):
            continue
        ts = parsear_iso(e.get("timestamp"))
        if ts is not None and limite <= ts <= ahora_utc:
            total += 1
    return total


def ultima_accion_actuador(entradas: list[dict]) -> str | None:
    """Devuelve la última acción física ejecutada registrada en memoria."""
    ultimo_ts: datetime | None = None
    ultima_acc: str | None = None
    for e in entradas:
        acc = e.get("accion_ejecutada")
        if not acc:
            continue
        ts = parsear_iso(e.get("timestamp"))
        if ts is None:
            ultima_acc = str(acc)
            continue
        if ultimo_ts is None or ts >= ultimo_ts:
            ultimo_ts = ts
            ultima_acc = str(acc)
    return ultima_acc


def resumen_aciertos(entradas: list[dict]) -> dict:
    """Calcula métricas agregadas de aciertos y errores sobre `memoria.jsonl`."""
    evaluadas = [e["evaluacion"] for e in entradas if isinstance(e.get("evaluacion"), dict)]
    total = len(evaluadas)
    if total == 0:
        return {
            "total_registros": len(entradas),
            "evaluadas": 0,
            "aciertos": 0,
            "errores": 0,
            "tasa_acierto_pct": None,
            "mae_evaluado": None,
            "conteo_clasificacion": {},
        }
    aciertos = sum(1 for ev in evaluadas if ev.get("acierto") is True)
    errores = total - aciertos
    errores_abs = [float(ev["error_abs"]) for ev in evaluadas if isinstance(ev.get("error_abs"), (int, float))]
    conteo: dict[str, int] = {}
    for ev in evaluadas:
        cls = str(ev.get("clasificacion", "desconocido"))
        conteo[cls] = conteo.get(cls, 0) + 1
    return {
        "total_registros": len(entradas),
        "evaluadas": total,
        "aciertos": aciertos,
        "errores": errores,
        "tasa_acierto_pct": round(100.0 * aciertos / total, 2),
        "mae_evaluado": round(sum(errores_abs) / len(errores_abs), 4) if errores_abs else None,
        "conteo_clasificacion": conteo,
    }
