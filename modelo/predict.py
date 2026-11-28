"""Inferencia con el modelo aprobado (solo `model.json`, sin joblib).

Uso desde otro componente:

    from modelo.predict import predecir
    r = predecir(lecturas)          # lecturas: lista de dicts {"timestamp", "temp_C", ...}
    if r["estado"] == "ok":
        usar(r["valor_predicho"])

Solo se usan ventanas completas (que ya terminaron). El valor actual es la
media de la última ventana completa y la predicción corresponde a la ventana
que termina `horizonte_s` segundos después.

Estados posibles:
    ok, sin_modelo, sin_datos, datos_desactualizados, sensor_desconectado,
    datos_insuficientes, prediccion_invalida
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta

import pandas as pd

from modelo import features
from modelo.download import DIR_MODELO, ModeloInvalido, cargar_modelo


def aplicar_modelo(modelo: dict, valor_actual: float, entradas: dict) -> float:
    """predicción = valor_actual + intercepto + Σ coef_i · x_i (orden de variables_entrada)."""
    cambio = modelo["intercepto"] + sum(
        c * entradas[v] for c, v in zip(modelo["coeficientes"], modelo["variables_entrada"])
    )
    return valor_actual + cambio


def _respuesta(modelo: dict | None, estado: str, detalle: str = "", **extra) -> dict:
    r = {
        "estado": estado,
        "variable": modelo["variable_objetivo"] if modelo else None,
        "valor_actual": None,
        "valor_predicho": None,
        "unidad": modelo["unidad"] if modelo else None,
        "horizonte_s": modelo["horizonte_s"] if modelo else None,
        "timestamp": None,
        "timestamp_objetivo": None,
        "model_version": modelo["model_version"] if modelo else None,
        "detalle": detalle,
    }
    r.update(extra)
    return r


def predecir(lecturas, modelo: dict | None = None, ahora: datetime | None = None, directorio_modelo=DIR_MODELO) -> dict:
    """Entrega una predicción o un estado degradado sin valor predicho.

    `lecturas`: lista de dicts o DataFrame con `timestamp` y la variable objetivo.
    `ahora`: hora de referencia (por defecto la hora local; los timestamps del
    dataset son locales sin zona horaria).
    """
    if modelo is None:
        try:
            modelo = cargar_modelo(directorio_modelo)
        except ModeloInvalido as e:
            return _respuesta(None, "sin_modelo", f"El sistema no dispone de un modelo aprobado: {e}")

    var = modelo["variable_objetivo"]
    ventana = modelo["ventana_s"]
    ahora = pd.Timestamp(ahora if ahora is not None else datetime.now())
    if ahora.tzinfo is not None:
        ahora = ahora.tz_localize(None)

    df = pd.DataFrame(lecturas) if not isinstance(lecturas, pd.DataFrame) else lecturas
    if df.empty or "timestamp" not in df.columns:
        return _respuesta(modelo, "sin_datos", "No se recibieron lecturas")
    if var not in df.columns:
        return _respuesta(modelo, "sensor_desconectado", f"Las lecturas no incluyen '{var}'")
    df = features.preparar_lecturas(df[["timestamp", var]], columnas=["timestamp", var])
    df = df[df["timestamp"] <= ahora]
    if df.empty:
        return _respuesta(modelo, "sin_datos", "No hay lecturas anteriores a la hora de referencia")

    # Lecturas recientes (aunque sean inválidas) para distinguir el tipo de fallo.
    limite = ahora - timedelta(seconds=modelo["antiguedad_maxima_s"])
    recientes = df[df["timestamp"] >= limite]
    if recientes.empty:
        return _respuesta(modelo, "datos_desactualizados", f"Última lectura: {df['timestamp'].max()}")
    if recientes[var].isna().all():
        return _respuesta(modelo, "sensor_desconectado", f"Sin valores válidos de '{var}' recientes")

    ventanas = features.agregar_ventanas(df, var, ventana, modelo["min_lecturas_ventana"])
    # Grilla completa hasta la última ventana ya terminada.
    ultima_inicio = ahora.floor(f"{ventana}s") - pd.Timedelta(seconds=ventana)
    grilla = pd.date_range(end=ultima_inicio, periods=modelo["ventanas_requeridas"], freq=f"{ventana}s")
    ventanas = ventanas.reindex(ventanas.index.union(grilla))
    ventanas["suficiente"] = ventanas["suficiente"].fillna(False).astype(bool)
    ventanas["n"] = ventanas["n"].fillna(0)
    ventanas = ventanas.loc[:ultima_inicio]
    ultimas = ventanas.loc[grilla]
    if not ultimas["suficiente"].all():
        faltan = int((~ultimas["suficiente"]).sum())
        return _respuesta(
            modelo,
            "datos_insuficientes",
            f"{faltan} de {len(grilla)} ventanas requeridas sin lecturas suficientes",
        )

    X = features.construir_variables(ventanas, modelo["variables_entrada"]).loc[ultima_inicio]
    actual = float(ventanas.loc[ultima_inicio, "media"])
    entradas = {k: float(v) for k, v in X.items()}
    t = ultima_inicio + pd.Timedelta(seconds=ventana)
    base = dict(
        valor_actual=round(actual, 4),
        timestamp=t.isoformat(),
        timestamp_objetivo=(t + pd.Timedelta(seconds=modelo["horizonte_s"])).isoformat(),
    )
    if not all(math.isfinite(v) for v in entradas.values()):
        return _respuesta(modelo, "datos_insuficientes", "Variables de entrada incompletas", **base)
    pred = aplicar_modelo(modelo, actual, entradas)
    lo, hi = modelo["rango_valido"]
    if not math.isfinite(pred) or not lo <= pred <= hi:
        return _respuesta(modelo, "prediccion_invalida", f"Predicción fuera de rango: {pred}", **base)
    return _respuesta(modelo, "ok", valor_predicho=round(pred, 4), **base)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Predicción a partir de un CSV de lecturas recientes")
    p.add_argument("csv", help="CSV con timestamp y la variable objetivo")
    p.add_argument("--ahora", help="Hora de referencia ISO (por defecto, la última lectura + 1 ventana)")
    p.add_argument("--modelo", default=str(DIR_MODELO), help="Directorio con model.json y model.sha256")
    a = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    df = pd.read_csv(a.csv)
    if a.ahora:
        ahora = pd.Timestamp(a.ahora)
    else:
        ahora = pd.to_datetime(df["timestamp"]).max().ceil("20s")
    print(json.dumps(predecir(df, ahora=ahora, directorio_modelo=a.modelo), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
