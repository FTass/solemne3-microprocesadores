"""Carga, limpieza y preparación temporal de datos.

Las mismas funciones se usan en entrenamiento y en inferencia, para que las
variables de entrada se calculen siempre igual.

Decisiones principales:
- Se agrupan las lecturas en ventanas regulares de 20 s (calendario, cerradas
  por la izquierda). Una ventana con pocas lecturas válidas queda vacía (NaN).
- Las lecturas fuera de rango o inválidas (p. ej. dist_cm = -1) se convierten
  en NaN; nunca se interpola, ni hacia atrás ni hacia adelante.
- Las discontinuidades se conservan como ventanas vacías dentro de una grilla
  regular, por lo que un desplazamiento de k ventanas equivale siempre a
  k * 20 s y el horizonte no se altera.
- Todas las variables de entrada usan solo la ventana actual y anteriores.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

COLUMNAS = ["timestamp", "temp_C", "hum_pct", "luz_lux", "dist_cm", "bpm", "movimiento"]

# Rangos físicos plausibles (sensores de interior). Fuera de rango -> NaN.
RANGOS_VALIDOS = {
    "temp_C": (-10.0, 60.0),
    "hum_pct": (0.0, 100.0),
    "luz_lux": (0.0, 100_000.0),
    "dist_cm": (0.0, 500.0),  # -1 indica medición inválida del ultrasónico
}

VENTANA_S = 20
MIN_LECTURAS_VENTANA = 5  # de ~10 esperadas con muestreo cada 2 s

# Definición de las variables de entrada candidatas. Todas dependen solo del
# sensor de la variable objetivo y de ventanas actuales o pasadas.
#   ultima_menos_media: última lectura cruda de la ventana actual - media de la ventana actual
#   tendencia_1v:       media[t] - media[t-1]
#   tendencia_3v:       promedio(t-2..t) - promedio(t-5..t-3)
#   tendencia_15v:      promedio(t-14..t) - promedio(t-29..t-15)
DEFINICIONES = {
    "ultima_menos_media": "ultima lectura cruda de la ventana actual menos la media de la ventana actual",
    "tendencia_1v": "media[t] - media[t-1]",
    "tendencia_3v": "promedio(media[t-2..t]) - promedio(media[t-5..t-3])",
    "tendencia_15v": "promedio(media[t-14..t]) - promedio(media[t-29..t-15])",
}
VENTANAS_REQUERIDAS = {  # nº de ventanas consecutivas necesarias (incluida la actual)
    "ultima_menos_media": 1,
    "tendencia_1v": 2,
    "tendencia_3v": 6,
    "tendencia_15v": 30,
}


def cargar_csv(rutas: str | Path | Iterable[str | Path]) -> pd.DataFrame:
    """Lee uno o varios CSV, valida columnas, parsea y ordena timestamps.

    Si hay timestamps repetidos entre archivos (exportaciones solapadas), se
    conserva la primera aparición.
    """
    if isinstance(rutas, (str, Path)):
        rutas = [rutas]
    partes = [pd.read_csv(r) for r in rutas]
    if not partes:
        raise ValueError("No se recibió ningún archivo de datos")
    df = pd.concat(partes, ignore_index=True)
    return preparar_lecturas(df)


def preparar_lecturas(df: pd.DataFrame, columnas: Iterable[str] | None = None) -> pd.DataFrame:
    """Valida columnas, parsea timestamps, ordena y marca valores inválidos como NaN.

    `columnas` limita la validación a las columnas que realmente se usarán
    (en inferencia basta con `timestamp` y la variable objetivo).
    """
    requeridas = list(columnas) if columnas is not None else COLUMNAS
    faltantes = [c for c in requeridas if c not in df.columns]
    if faltantes:
        raise ValueError(f"Faltan columnas requeridas: {faltantes}")
    df = df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    df = df.dropna(subset=["timestamp"])
    df = df.sort_values("timestamp", kind="stable")
    df = df.drop_duplicates(subset="timestamp", keep="first").reset_index(drop=True)
    for col, (lo, hi) in RANGOS_VALIDOS.items():
        if col in df.columns:
            v = pd.to_numeric(df[col], errors="coerce")
            df[col] = v.where((v >= lo) & (v <= hi))
    return df


def agregar_ventanas(
    df: pd.DataFrame,
    variable: str,
    ventana_s: int = VENTANA_S,
    min_lecturas: int = MIN_LECTURAS_VENTANA,
) -> pd.DataFrame:
    """Agrupa una variable en ventanas regulares.

    Devuelve un DataFrame indexado por el inicio de cada ventana con columnas
    `media`, `ultima`, `n` (lecturas válidas) y `suficiente`. Las ventanas sin
    lecturas suficientes quedan con `media` y `ultima` en NaN. La grilla es
    continua: los huecos temporales aparecen como ventanas vacías.
    """
    serie = df.set_index("timestamp")[variable]
    g = serie.resample(f"{ventana_s}s", closed="left", label="left")
    out = pd.DataFrame({"media": g.mean(), "ultima": g.last(), "n": g.count()})
    out["suficiente"] = out["n"] >= min_lecturas
    out.loc[~out["suficiente"], ["media", "ultima"]] = np.nan
    return out


def construir_variables(ventanas: pd.DataFrame, variables: Iterable[str]) -> pd.DataFrame:
    """Calcula las variables de entrada para cada ventana usando solo el pasado."""
    m = ventanas["media"]
    X = pd.DataFrame(index=ventanas.index)
    for nombre in variables:
        if nombre == "ultima_menos_media":
            X[nombre] = ventanas["ultima"] - m
        elif nombre == "tendencia_1v":
            X[nombre] = m - m.shift(1)
        elif nombre == "tendencia_3v":
            r = m.rolling(3, min_periods=3).mean()
            X[nombre] = r - r.shift(3)
        elif nombre == "tendencia_15v":
            r = m.rolling(15, min_periods=15).mean()
            X[nombre] = r - r.shift(15)
        else:
            raise ValueError(f"Variable de entrada desconocida: {nombre}")
    return X


def objetivo_futuro(ventanas: pd.DataFrame, horizonte_ventanas: int) -> pd.Series:
    """Cambio de la media entre la ventana actual y la ventana t + h.

    El modelo predice este cambio; la predicción absoluta es valor_actual + cambio.
    La persistencia equivale a predecir un cambio igual a cero.
    """
    m = ventanas["media"]
    return m.shift(-horizonte_ventanas) - m


def resumen_ventanas(ventanas: pd.DataFrame) -> dict:
    """Estadísticas simples de calidad de las ventanas."""
    return {
        "ventanas_totales": int(len(ventanas)),
        "ventanas_insuficientes": int((~ventanas["suficiente"]).sum()),
        "lecturas_por_ventana_media": round(float(ventanas["n"].mean()), 3),
        "inicio": str(ventanas.index.min()),
        "fin": str(ventanas.index.max()),
    }
