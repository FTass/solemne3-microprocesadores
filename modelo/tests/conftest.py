import json

import numpy as np
import pandas as pd
import pytest

from modelo.download import texto_hash


def lecturas_sinteticas(horas: float = 6, inicio: str = "2026-10-18 00:00:00", semilla: int = 0) -> pd.DataFrame:
    """Lecturas cada 2 s con temperatura suave + ruido, cuantizada a 0,1 °C."""
    rng = np.random.default_rng(semilla)
    n = int(horas * 3600 / 2)
    t = pd.date_range(inicio, periods=n, freq="2s")
    seg = np.arange(n) * 2.0
    temp = 24 + 2 * np.sin(2 * np.pi * seg / 7200) + rng.normal(0, 0.03, n)
    return pd.DataFrame({
        "timestamp": t.strftime("%Y-%m-%dT%H:%M:%S"),
        "temp_C": np.round(temp, 1),
        "hum_pct": np.round(50 + rng.normal(0, 0.5, n)),
        "luz_lux": np.abs(rng.normal(10, 1, n)).round(1),
        "dist_cm": rng.normal(196, 1, n).round(2),
        "bpm": 0,
        "movimiento": 0,
    })


@pytest.fixture
def df_sintetico():
    return lecturas_sinteticas()


def modelo_ejemplo(**cambios) -> dict:
    m = {
        "schema_version": "1.0",
        "model_version": 1,
        "fecha_entrenamiento": "2026-11-28T00:00:00+00:00",
        "algoritmo": "regresion_lineal_lad",
        "variable_objetivo": "temp_C",
        "unidad": "°C",
        "horizonte_s": 120,
        "horizonte_ventanas": 6,
        "ventana_s": 20,
        "min_lecturas_ventana": 5,
        "intervalo_muestreo_s": 2,
        "tipo_objetivo": "cambio",
        "variables_entrada": ["ultima_menos_media", "tendencia_1v"],
        "ventanas_requeridas": 2,
        "coeficientes": [1.5, 0.5],
        "intercepto": 0.01,
        "rango_valido": [-10.0, 60.0],
        "antiguedad_maxima_s": 60,
        "metricas": {"mae_modelo": 0.02, "mae_persistencia": 0.03, "rmse_modelo": 0.05, "rmse_persistencia": 0.06},
    }
    m.update(cambios)
    return m


def serializar(m: dict) -> tuple[bytes, str]:
    contenido = json.dumps(m, ensure_ascii=False).encode("utf-8")
    return contenido, texto_hash(contenido)


@pytest.fixture
def dir_modelo_valido(tmp_path):
    d = tmp_path / "publicado"
    d.mkdir()
    contenido, h = serializar(modelo_ejemplo())
    (d / "model.json").write_bytes(contenido)
    (d / "model.sha256").write_text(h, encoding="utf-8")
    return d
