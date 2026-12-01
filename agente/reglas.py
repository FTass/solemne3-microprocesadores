"""Motor de decisión basado en reglas deterministas (sin LLM) y validación de guardarraíles."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from pathlib import Path
from typing import Collection

import numpy as np
import pandas as pd

from agente.memoria import (
    acciones_ultima_hora,
    alertas_ultima_hora,
    asegurar_utc,
    iso_utc,
    parsear_iso,
    segundos_desde_ultima_accion,
    ultima_accion_actuador,
)

RUTA_POLITICAS_DEFECTO = Path(__file__).resolve().parent / "drive_templates" / "politicas.json"


class PoliticaInvalida(Exception):
    """Error lanzado cuando `politicas.json` no cumple el esquema o sus guardarraíles son inseguros."""


def _es_numero(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def validar_politicas(politicas: dict) -> dict:
    """Valida esquema y consistencia de `politicas.json`."""
    if not isinstance(politicas, dict):
        raise PoliticaInvalida("politicas.json debe ser un objeto JSON")

    requeridos = [
        "schema_version",
        "equipo",
        "variable_critica",
        "actuador",
        "estado_seguro",
        "acciones_permitidas",
        "reglas",
        "limites",
    ]
    for campo in requeridos:
        if campo not in politicas:
            raise PoliticaInvalida(f"Falta el campo obligatorio '{campo}' en politicas.json")

    acciones = politicas["acciones_permitidas"]
    if not isinstance(acciones, list) or not acciones or not all(isinstance(a, str) and a for a in acciones):
        raise PoliticaInvalida("'acciones_permitidas' debe ser una lista no vacía de strings")
    if politicas["estado_seguro"] not in acciones:
        raise PoliticaInvalida("'estado_seguro' debe estar incluido en 'acciones_permitidas'")

    reglas = politicas["reglas"]
    if not isinstance(reglas, dict):
        raise PoliticaInvalida("'reglas' debe ser un objeto")
    for k in ("umbral_encender_c", "umbral_apagar_c", "pendiente_minima_c_por_min", "ventana_tendencia_s"):
        if k not in reglas or not _es_numero(reglas[k]):
            raise PoliticaInvalida(f"Regla '{k}' faltante o no numérica")
    if reglas["umbral_apagar_c"] > reglas["umbral_encender_c"]:
        raise PoliticaInvalida("'umbral_apagar_c' no puede ser mayor que 'umbral_encender_c'")
    if reglas["ventana_tendencia_s"] <= 0:
        raise PoliticaInvalida("'ventana_tendencia_s' debe ser positivo")

    lim = politicas["limites"]
    if not isinstance(lim, dict):
        raise PoliticaInvalida("'limites' debe ser un objeto")
    for k in (
        "duracion_min_s",
        "duracion_max_s",
        "duracion_defecto_s",
        "ttl_orden_s",
        "max_acciones_por_hora",
        "tiempo_minimo_entre_acciones_s",
        "max_alertas_por_hora",
        "prioridad_manual_s",
    ):
        if k not in lim or not _es_numero(lim[k]) or lim[k] < 0:
            raise PoliticaInvalida(f"Límite '{k}' faltante o inválido")
    if not (lim["duracion_min_s"] <= lim["duracion_defecto_s"] <= lim["duracion_max_s"]):
        raise PoliticaInvalida("Se requiere duracion_min_s <= duracion_defecto_s <= duracion_max_s")
    if lim["ttl_orden_s"] <= 0:
        raise PoliticaInvalida("'ttl_orden_s' debe ser mayor a 0")

    restr = politicas.get("restricciones", {})
    if restr.get("puede_modificar_firmware") is True:
        raise PoliticaInvalida("El agente nunca puede tener permiso para modificar firmware")
    if restr.get("puede_modificar_umbrales_nodo") is True:
        raise PoliticaInvalida("El agente nunca puede tener permiso para modificar umbrales de un nodo")

    return politicas


def cargar_politicas_defecto() -> dict:
    datos = json.loads(RUTA_POLITICAS_DEFECTO.read_text(encoding="utf-8"))
    return validar_politicas(datos)


def proyectar_tendencia(
    lecturas_df: pd.DataFrame,
    variable: str,
    ahora: datetime,
    ventana_s: int = 300,
) -> dict:
    """Estima la pendiente reciente (°C/min) de `variable` mediante regresión lineal simple."""
    vacio = {
        "n_lecturas": 0,
        "pendiente_c_por_min": 0.0,
        "valor_inicio": None,
        "valor_fin": None,
        "duracion_observada_s": 0.0,
    }
    if lecturas_df.empty or "timestamp" not in lecturas_df.columns or variable not in lecturas_df.columns:
        return vacio

    ahora_ts = pd.Timestamp(ahora)
    if ahora_ts.tzinfo is not None:
        ahora_ts = ahora_ts.tz_localize(None)

    df = lecturas_df[["timestamp", variable]].copy()
    ts = pd.to_datetime(df["timestamp"], errors="coerce")
    if ts.dt.tz is not None:
        ts = ts.dt.tz_convert("UTC").dt.tz_localize(None)
    df["ts"] = ts
    df[variable] = pd.to_numeric(df[variable], errors="coerce")
    df = df.dropna(subset=["ts", variable])
    df = df[(df["ts"] <= ahora_ts) & (df["ts"] >= ahora_ts - pd.Timedelta(seconds=ventana_s))]
    df = df.sort_values("ts")
    if len(df) < 2:
        if len(df) == 1:
            v = float(df[variable].iloc[0])
            return {**vacio, "n_lecturas": 1, "valor_inicio": round(v, 4), "valor_fin": round(v, 4)}
        return vacio

    t_min = (df["ts"] - df["ts"].iloc[0]).dt.total_seconds().to_numpy(dtype=float) / 60.0
    y = df[variable].to_numpy(dtype=float)
    duracion_s = float((df["ts"].iloc[-1] - df["ts"].iloc[0]).total_seconds())
    if duracion_s <= 0 or float(np.var(t_min)) == 0.0:
        return {
            "n_lecturas": int(len(df)),
            "pendiente_c_por_min": 0.0,
            "valor_inicio": round(float(y[0]), 4),
            "valor_fin": round(float(y[-1]), 4),
            "duracion_observada_s": round(duracion_s, 2),
        }

    pendiente = float(np.polyfit(t_min, y, 1)[0])
    if not math.isfinite(pendiente):
        pendiente = 0.0
    return {
        "n_lecturas": int(len(df)),
        "pendiente_c_por_min": round(pendiente, 5),
        "valor_inicio": round(float(y[0]), 4),
        "valor_fin": round(float(y[-1]), 4),
        "duracion_observada_s": round(duracion_s, 2),
    }


def id_decision(equipo: str, ahora: datetime) -> str:
    """Genera ID determinista de orden compatible con la rúbrica (ej. `eqXX-20261201T1016`)."""
    return f"{equipo}-{asegurar_utc(ahora):%Y%m%dT%H%M}"


def evaluar_guardarrailes_accion(
    accion: str,
    duracion_s: int,
    politicas: dict,
    memoria: list[dict],
    ahora: datetime,
) -> tuple[bool, str | None]:
    """Verifica todos los guardarraíles de `politicas.json` antes de aprobar una acción física."""
    lim = politicas["limites"]
    if accion not in politicas["acciones_permitidas"]:
        return False, f"accion_no_permitida:{accion}"
    if not (lim["duracion_min_s"] <= duracion_s <= lim["duracion_max_s"]):
        return False, f"duracion_fuera_de_rango:{duracion_s}"

    conteo_hora = acciones_ultima_hora(memoria, ahora)
    if conteo_hora >= lim["max_acciones_por_hora"]:
        return False, f"limite_acciones_hora_alcanzado:{conteo_hora}/{lim['max_acciones_por_hora']}"

    seg_ultima = segundos_desde_ultima_accion(memoria, ahora)
    if seg_ultima is not None and seg_ultima < lim["tiempo_minimo_entre_acciones_s"]:
        restante = int(math.ceil(lim["tiempo_minimo_entre_acciones_s"] - seg_ultima))
        return False, f"cooldown_activo:faltan_{restante}s"

    return True, None


def validar_orden_para_ejecucion(
    orden: dict,
    politicas: dict,
    ahora: datetime,
    ids_procesados: Collection[str] = (),
    memoria_reciente: list[dict] | None = None,
    ultima_orden_manual_ts: datetime | None = None,
) -> tuple[bool, str]:
    """Valida una orden descargada desde Drive en la máquina líder antes de publicarla por MQTT."""
    if not isinstance(orden, dict):
        return False, "orden_no_es_objeto"

    campos_req = ("id", "actuador", "accion", "duracion_s", "origen", "motivo", "expira")
    for campo in campos_req:
        if campo not in orden:
            return False, f"falta_campo:{campo}"

    if orden["accion"] == "ninguna":
        return False, "sin_accion_fisica"

    if str(orden["id"]) in set(ids_procesados):
        return False, f"orden_repetida:{orden['id']}"

    if orden["actuador"] != politicas["actuador"]:
        return False, f"actuador_no_autorizado:{orden['actuador']}"

    if orden["origen"] != "agente":
        return False, f"origen_invalido:{orden['origen']}"

    expira = parsear_iso(orden.get("expira"))
    ahora_utc = asegurar_utc(ahora)
    if expira is None:
        return False, "expira_invalido"
    if expira <= ahora_utc:
        return False, "orden_vencida"

    if not _es_numero(orden["duracion_s"]):
        return False, "duracion_no_numerica"

    if ultima_orden_manual_ts is not None:
        manual_utc = asegurar_utc(ultima_orden_manual_ts)
        transcurrido = (ahora_utc - manual_utc).total_seconds()
        prioridad_s = float(politicas["limites"]["prioridad_manual_s"])
        if 0 <= transcurrido < prioridad_s:
            restante = int(math.ceil(prioridad_s - transcurrido))
            return False, f"prioridad_orden_manual_activa:faltan_{restante}s"

    ok_guard, motivo_guard = evaluar_guardarrailes_accion(
        str(orden["accion"]),
        int(orden["duracion_s"]),
        politicas,
        memoria_reciente or [],
        ahora_utc,
    )
    if not ok_guard:
        return False, motivo_guard or "guardarrailes_rechazados"

    return True, "ok"


def decidir(
    prediccion: dict,
    lecturas_df: pd.DataFrame,
    politicas: dict,
    memoria: list[dict],
    ahora: datetime,
    equipo_override: str | None = None,
) -> dict:
    """Ejecuta el ciclo de decisión por reglas deterministas (sin LLM).

    Devuelve un dict con:
      - `decision_json`: objeto listo para escribir en `decision.json`
      - `registro_memoria`: entrada lista para anexar a `memoria.jsonl`
      - `tendencia`: resumen de la proyección lineal
      - `alerta`: dict con `{emitir, bloqueada_por_limite, severidad, mensaje}`
      - `propuestas`: sugerencias no invasivas para el informe (nunca cambia firmware/umbrales)
    """
    validar_politicas(politicas)
    ahora_utc = asegurar_utc(ahora)
    equipo = (equipo_override or politicas["equipo"]).strip() or "eqXX"
    var = politicas["variable_critica"]
    unidad = politicas.get("unidad", "°C")
    actuador = politicas["actuador"]
    reglas = politicas["reglas"]
    lim = politicas["limites"]

    umbral_on = float(reglas["umbral_encender_c"])
    umbral_off = float(reglas["umbral_apagar_c"])
    pendiente_min = float(reglas["pendiente_minima_c_por_min"])
    ventana_tend_s = int(reglas["ventana_tendencia_s"])
    horizonte_proy_s = int(politicas.get("horizonte_proyeccion_s", 300))

    tendencia = proyectar_tendencia(lecturas_df, var, ahora_utc, ventana_s=ventana_tend_s)
    estado_modelo = str(prediccion.get("estado", "desconocido"))
    valor_actual = prediccion.get("valor_actual")
    valor_predicho = prediccion.get("valor_predicho")
    horizonte_s = prediccion.get("horizonte_s") or politicas.get("horizonte_modelo_s", 120)

    accion_propuesta: str | None = None
    duracion_propuesta: int = int(lim["duracion_defecto_s"])
    motivo = ""
    requiere_alerta = False
    severidad_alerta = "info"
    propuestas: list[str] = []

    if estado_modelo != "ok" or valor_predicho is None or valor_actual is None:
        motivo = (
            f"Estado degradado ({estado_modelo}): {prediccion.get('detalle', 'sin detalle')}. "
            f"Sin acción física; el actuador permanece en control seguro ({politicas['estado_seguro']})."
        )
        requiere_alerta = estado_modelo in {"sensor_desconectado", "datos_desactualizados", "sin_modelo"}
        severidad_alerta = "warning" if requiere_alerta else "info"
        propuestas.append(
            f"Revisar pipeline de datos/modelo por estado '{estado_modelo}' antes de ajustar umbrales."
        )
    else:
        val_act = float(valor_actual)
        val_pred = float(valor_predicho)
        pendiente = float(tendencia["pendiente_c_por_min"])
        valor_proyectado = val_act + pendiente * (horizonte_proy_s / 60.0)
        estado_previo = ultima_accion_actuador(memoria)

        if val_pred >= umbral_on:
            accion_propuesta = "encender"
            motivo = (
                f"La predicción de {var} ({val_pred:.2f} {unidad} en {horizonte_s} s) "
                f"supera el umbral de {umbral_on:.2f} {unidad} (actual: {val_act:.2f} {unidad})."
            )
            requiere_alerta = True
            severidad_alerta = "alta"
        elif pendiente >= pendiente_min and valor_proyectado >= umbral_on:
            accion_propuesta = "encender"
            minutos_cruce = max(0.0, (umbral_on - val_act) / pendiente) if val_act < umbral_on else 0.0
            motivo = (
                f"La proyección por tendencia (+{pendiente:.2f} {unidad}/min) cruza el umbral de "
                f"{umbral_on:.2f} {unidad} en {minutos_cruce:.1f} min "
                f"(actual: {val_act:.2f} {unidad}, predicho {horizonte_s} s: {val_pred:.2f} {unidad})."
            )
            requiere_alerta = True
            severidad_alerta = "media"
        elif val_act <= umbral_off and val_pred <= umbral_off and estado_previo == "encender":
            accion_propuesta = "apagar"
            motivo = (
                f"{var} descendió bajo el umbral de apagado ({umbral_off:.2f} {unidad}): "
                f"actual {val_act:.2f} {unidad}, predicho {val_pred:.2f} {unidad}. Se apaga {actuador}."
            )
            requiere_alerta = False
        else:
            motivo = (
                f"{var} dentro de rango normal (actual: {val_act:.2f} {unidad}, "
                f"predicho {horizonte_s} s: {val_pred:.2f} {unidad}, umbral: {umbral_on:.2f} {unidad}). "
                f"No se requiere acción."
            )

    # Aplicar guardarraíles sobre acción física
    accion_ejecutada: str | None = None
    bloqueada_por: str | None = None
    if accion_propuesta is not None:
        ok_guard, motivo_bloqueo = evaluar_guardarrailes_accion(
            accion_propuesta, duracion_propuesta, politicas, memoria, ahora_utc
        )
        if ok_guard:
            accion_ejecutada = accion_propuesta
        else:
            bloqueada_por = motivo_bloqueo
            motivo = f"{motivo} [Bloqueada por guardarraíl: {motivo_bloqueo}]"
            propuestas.append(
                f"Acción '{accion_propuesta}' retenida por guardarraíl ({motivo_bloqueo}); "
                "evaluar si corresponde revisar límites en politicas.json."
            )

    # Aplicar guardarraíl sobre alertas por hora
    alerta_bloqueada = False
    emitir_alerta = False
    if requiere_alerta:
        conteo_alertas = alertas_ultima_hora(memoria, ahora_utc)
        if conteo_alertas < int(lim["max_alertas_por_hora"]):
            emitir_alerta = True
        else:
            alerta_bloqueada = True

    dec_id = id_decision(equipo, ahora_utc)
    expira_utc = ahora_utc + timedelta(seconds=int(lim["ttl_orden_s"]))

    decision_json = {
        "id": dec_id,
        "actuador": actuador,
        "accion": accion_ejecutada if accion_ejecutada is not None else "ninguna",
        "duracion_s": duracion_propuesta if accion_ejecutada is not None else 0,
        "origen": "agente",
        "motivo": motivo,
        "expira": iso_utc(expira_utc),
        "equipo": equipo,
        "modo_operacion": "reglas",
        "generado_en": iso_utc(ahora_utc),
        "accion_propuesta": accion_propuesta,
        "bloqueada_por": bloqueada_por,
        "prediccion": {
            "estado": estado_modelo,
            "variable": var,
            "valor_actual": valor_actual,
            "valor_predicho": valor_predicho,
            "unidad": unidad,
            "horizonte_s": horizonte_s,
            "model_version": prediccion.get("model_version"),
            "timestamp_objetivo": prediccion.get("timestamp_objetivo"),
        },
        "tendencia": tendencia,
    }

    ts_obj_iso = None
    if prediccion.get("timestamp_objetivo"):
        ts_parsed = parsear_iso(prediccion.get("timestamp_objetivo"))
        ts_obj_iso = iso_utc(ts_parsed) if ts_parsed else prediccion.get("timestamp_objetivo")

    registro_memoria = {
        "id": dec_id,
        "timestamp": iso_utc(ahora_utc),
        "equipo": equipo,
        "modo_operacion": "reglas",
        "variable": var,
        "valor_actual": valor_actual,
        "valor_predicho": valor_predicho,
        "timestamp_objetivo": ts_obj_iso,
        "tendencia_c_por_min": tendencia["pendiente_c_por_min"],
        "estado_modelo": estado_modelo,
        "accion_propuesta": accion_propuesta,
        "accion_ejecutada": accion_ejecutada,
        "actuador": actuador,
        "duracion_s": duracion_propuesta if accion_ejecutada is not None else 0,
        "bloqueada_por": bloqueada_por,
        "alerta_enviada": emitir_alerta,
        "motivo": motivo,
        "evaluacion": None,
    }

    mensaje_alerta = (
        f"[{equipo}] Alerta del agente ({severidad_alerta.upper()})\n"
        f"ID: {dec_id}\n"
        f"Acción: {decision_json['accion']} ({actuador})\n"
        f"Motivo: {motivo}"
    )

    return {
        "decision_json": decision_json,
        "registro_memoria": registro_memoria,
        "tendencia": tendencia,
        "alerta": {
            "emitir": emitir_alerta,
            "requerida": requiere_alerta,
            "bloqueada_por_limite": alerta_bloqueada,
            "severidad": severidad_alerta,
            "mensaje": mensaje_alerta,
        },
        "propuestas": propuestas,
    }
