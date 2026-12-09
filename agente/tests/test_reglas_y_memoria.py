from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from agente.memoria import evaluar_memoria, iso_utc, resumen_aciertos
from agente.reglas import (
    PoliticaInvalida,
    cargar_politicas_defecto,
    decidir,
    proyectar_tendencia,
    validar_politicas,
)


def _df_rampa(inicio: datetime, n: int, temp_ini: float, paso_c: float, cada_s: int = 2) -> pd.DataFrame:
    filas = []
    for i in range(n):
        ts = inicio + timedelta(seconds=i * cada_s)
        filas.append({"timestamp": ts.replace(tzinfo=None).isoformat(), "temp_C": round(temp_ini + i * paso_c, 4)})
    return pd.DataFrame(filas)


def _pred_ok(actual: float, predicho: float, ahora: datetime) -> dict:
    return {
        "estado": "ok",
        "variable": "temp_C",
        "valor_actual": actual,
        "valor_predicho": predicho,
        "unidad": "°C",
        "horizonte_s": 120,
        "timestamp": ahora.replace(tzinfo=None).isoformat(),
        "timestamp_objetivo": (ahora + timedelta(seconds=120)).replace(tzinfo=None).isoformat(),
        "model_version": 2,
        "detalle": "",
    }


def test_validar_politicas_defecto_y_restricciones():
    pol = cargar_politicas_defecto()
    assert validar_politicas(pol)["actuador"] == "led"

    pol_mala = dict(pol, restricciones={"puede_modificar_firmware": True, "puede_modificar_umbrales_nodo": False})
    with pytest.raises(PoliticaInvalida, match="firmware"):
        validar_politicas(pol_mala)

    pol_umbrales = dict(pol, reglas=dict(pol["reglas"], umbral_apagar_c=29.0, umbral_encender_c=27.5))
    with pytest.raises(PoliticaInvalida, match="umbral_apagar_c"):
        validar_politicas(pol_umbrales)


def test_regla_enciende_por_prediccion_sobre_umbral_caos_6():
    ahora = datetime(2026, 12, 1, 10, 16, 0, tzinfo=timezone.utc)
    pol = cargar_politicas_defecto()
    df = _df_rampa(ahora - timedelta(seconds=120), 60, 26.8, 0.02)

    res = decidir(_pred_ok(27.4, 27.9, ahora), df, pol, memoria=[], ahora=ahora)
    dec = res["decision_json"]
    assert dec["id"] == "eq07-20261201T1016"
    assert dec["accion"] == "encender"
    assert dec["actuador"] == "led"
    assert dec["duracion_s"] == 120
    assert dec["origen"] == "agente"
    assert dec["modo_operacion"] == "reglas"
    assert dec["expira"] == "2026-12-01T10:21:00Z"
    assert res["alerta"]["emitir"] is True


def test_regla_enciende_anticipado_por_tendencia():
    ahora = datetime(2026, 12, 1, 10, 20, 0, tzinfo=timezone.utc)
    pol = cargar_politicas_defecto()
    # Sube +0.3 °C/min (0.01 °C cada 2 s), actual 26.8 °C -> en 5 min proyecta 28.3 °C >= 27.5 °C
    df = _df_rampa(ahora - timedelta(seconds=180), 91, 25.9, 0.01)
    tend = proyectar_tendencia(df, "temp_C", ahora, ventana_s=300)
    assert tend["pendiente_c_por_min"] > 0.25

    res = decidir(_pred_ok(26.8, 27.1, ahora), df, pol, memoria=[], ahora=ahora)
    assert res["decision_json"]["accion"] == "encender"
    assert "tendencia" in res["decision_json"]["motivo"].lower()


def test_regla_apaga_con_histeresis_si_estaba_encendido():
    ahora = datetime(2026, 12, 1, 10, 30, 0, tzinfo=timezone.utc)
    pol = cargar_politicas_defecto()
    df = _df_rampa(ahora - timedelta(seconds=120), 60, 26.2, -0.005)
    memoria_prev = [
        {"id": "eqXX-20261201T1015", "timestamp": "2026-12-01T10:15:00Z", "accion_ejecutada": "encender"}
    ]

    res = decidir(_pred_ok(26.0, 25.9, ahora), df, pol, memoria=memoria_prev, ahora=ahora)
    assert res["decision_json"]["accion"] == "apagar"


def test_guardarrailes_bloquean_por_cooldown_y_limite_hora():
    ahora = datetime(2026, 12, 1, 11, 0, 0, tzinfo=timezone.utc)
    pol = cargar_politicas_defecto()
    df = _df_rampa(ahora - timedelta(seconds=60), 30, 27.5, 0.01)

    # Cooldown activo (hace 60 s < 300 s)
    mem_cooldown = [
        {"id": "eqXX-20261201T1059", "timestamp": "2026-12-01T10:59:00Z", "accion_ejecutada": "encender"}
    ]
    res_cd = decidir(_pred_ok(27.8, 28.0, ahora), df, pol, memoria=mem_cooldown, ahora=ahora)
    assert res_cd["decision_json"]["accion"] == "ninguna"
    assert res_cd["decision_json"]["bloqueada_por"].startswith("cooldown_activo")

    # Límite de 4 acciones por hora alcanzado (espaciadas 10 min para no caer en cooldown)
    mem_limite = [
        {"id": f"eqXX-{i}", "timestamp": iso_utc(ahora - timedelta(minutes=10 * (i + 1))), "accion_ejecutada": "encender"}
        for i in range(4)
    ]
    res_lim = decidir(_pred_ok(27.8, 28.0, ahora), df, pol, memoria=mem_limite, ahora=ahora)
    assert res_lim["decision_json"]["accion"] == "ninguna"
    assert res_lim["decision_json"]["bloqueada_por"].startswith("limite_acciones_hora_alcanzado")


def test_guardarrailes_bloquean_exceso_de_alertas():
    ahora = datetime(2026, 12, 1, 11, 30, 0, tzinfo=timezone.utc)
    pol = cargar_politicas_defecto()
    df = _df_rampa(ahora - timedelta(seconds=60), 30, 27.8, 0.0)
    mem_alertas = [
        {"id": f"a-{i}", "timestamp": iso_utc(ahora - timedelta(minutes=5 * (i + 1))), "alerta_enviada": True}
        for i in range(pol["limites"]["max_alertas_por_hora"])
    ]
    res = decidir(_pred_ok(27.8, 28.0, ahora), df, pol, memoria=mem_alertas, ahora=ahora)
    assert res["alerta"]["requerida"] is True
    assert res["alerta"]["emitir"] is False
    assert res["alerta"]["bloqueada_por_limite"] is True


def test_estado_degradado_no_acciona_actuador():
    ahora = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    pol = cargar_politicas_defecto()
    pred_deg = {"estado": "sensor_desconectado", "valor_actual": None, "valor_predicho": None, "detalle": "sin temp_C"}
    res = decidir(pred_deg, pd.DataFrame(), pol, memoria=[], ahora=ahora)
    assert res["decision_json"]["accion"] == "ninguna"
    assert res["decision_json"]["duracion_s"] == 0
    assert res["alerta"]["emitir"] is True


def test_evaluacion_memoria_aciertos_y_errores():
    pol = cargar_politicas_defecto()
    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    t_obj_1 = t0 + timedelta(seconds=120)
    t_obj_2 = t0 + timedelta(seconds=240)
    ahora = t0 + timedelta(seconds=360)

    entradas = [
        {
            "id": "eqXX-1",
            "timestamp": iso_utc(t0),
            "estado_modelo": "ok",
            "valor_predicho": 28.0,
            "timestamp_objetivo": iso_utc(t_obj_1),
            "accion_propuesta": "encender",
            "evaluacion": None,
        },
        {
            "id": "eqXX-2",
            "timestamp": iso_utc(t0 + timedelta(seconds=120)),
            "estado_modelo": "ok",
            "valor_predicho": 28.0,
            "timestamp_objetivo": iso_utc(t_obj_2),
            "accion_propuesta": "encender",
            "evaluacion": None,
        },
    ]

    # En t_obj_1 realmente subió a 28.1 (acierto TP); en t_obj_2 bajó a 25.0 (error FP)
    df = pd.DataFrame(
        [
            {"timestamp": t_obj_1.replace(tzinfo=None).isoformat(), "temp_C": 28.1},
            {"timestamp": t_obj_2.replace(tzinfo=None).isoformat(), "temp_C": 25.0},
        ]
    )

    todas, modificadas = evaluar_memoria(entradas, df, pol, ahora=ahora)
    assert len(modificadas) == 2
    assert todas[0]["evaluacion"]["acierto"] is True
    assert todas[0]["evaluacion"]["clasificacion"] == "verdadero_positivo"
    assert todas[1]["evaluacion"]["acierto"] is False
    assert todas[1]["evaluacion"]["clasificacion"] == "falso_positivo"

    resumen = resumen_aciertos(todas)
    assert resumen["evaluadas"] == 2
    assert resumen["aciertos"] == 1
    assert resumen["errores"] == 1
    assert resumen["tasa_acierto_pct"] == 50.0
