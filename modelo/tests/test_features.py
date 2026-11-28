import numpy as np
import pandas as pd
import pytest

from modelo import features


def _df(ts, temp, **otros):
    base = {"timestamp": ts, "temp_C": temp}
    n = len(ts)
    for c in features.COLUMNAS[2:]:
        base[c] = otros.get(c, [0] * n)
    return pd.DataFrame(base)


def test_ordena_elimina_duplicados_y_marca_invalidos():
    df = _df(
        ["2026-01-01T00:00:04", "2026-01-01T00:00:00", "2026-01-01T00:00:02", "2026-01-01T00:00:02"],
        [25.0, 99.0, 24.0, 23.0],
        dist_cm=[-1, 100, 120, 130],
    )
    out = features.preparar_lecturas(df)
    assert out["timestamp"].is_monotonic_increasing
    assert len(out) == 3  # timestamp repetido eliminado
    assert np.isnan(out.loc[0, "temp_C"])  # 99 °C fuera de rango
    assert np.isnan(out.loc[2, "dist_cm"])  # -1 inválido
    assert out.loc[1, "temp_C"] == 24.0  # se conserva la primera aparición


def test_faltan_columnas():
    with pytest.raises(ValueError, match="Faltan columnas"):
        features.preparar_lecturas(pd.DataFrame({"timestamp": ["2026-01-01"], "temp_C": [1]}))


def test_ventanas_insuficientes_y_grilla_regular_con_huecos():
    ts = pd.date_range("2026-01-01 00:00:00", periods=10, freq="2s")  # ventana 0 completa
    ts = ts.append(pd.DatetimeIndex(["2026-01-01 00:00:22", "2026-01-01 00:00:24"]))  # ventana 1: 2 lecturas
    ts = ts.append(pd.date_range("2026-01-01 00:01:20", periods=10, freq="2s"))  # hueco y ventana 4
    df = features.preparar_lecturas(
        pd.DataFrame({"timestamp": ts, "temp_C": 20.0}), columnas=["timestamp", "temp_C"]
    )
    v = features.agregar_ventanas(df, "temp_C")
    assert (v.index.to_series().diff().dropna() == pd.Timedelta(seconds=20)).all()  # grilla regular
    assert list(v["suficiente"]) == [True, False, False, False, True]
    assert v["media"].isna().tolist() == [False, True, True, True, False]


def test_objetivo_futuro_respeta_horizonte_y_no_cruza_huecos():
    idx = pd.date_range("2026-01-01", periods=6, freq="20s")
    v = pd.DataFrame({"media": [1.0, 2.0, np.nan, 4.0, 5.0, 6.0]}, index=idx)
    y = features.objetivo_futuro(v, 2)
    assert y.iloc[0] == pytest.approx(np.nan, nan_ok=True)  # destino vacío -> sin etiqueta
    assert y.iloc[1] == 2.0  # 4 - 2
    assert y.iloc[3] == 2.0  # 6 - 4
    assert y.iloc[4:].isna().all()


def test_variables_no_usan_informacion_futura(df_sintetico):
    df = features.preparar_lecturas(df_sintetico)
    v = features.agregar_ventanas(df, "temp_C")
    X = features.construir_variables(v, features.DEFINICIONES.keys())
    t = 200
    alterado = v.copy()
    alterado.iloc[t + 1:, alterado.columns.get_loc("media")] += 100.0
    alterado.iloc[t + 1:, alterado.columns.get_loc("ultima")] += 100.0
    X2 = features.construir_variables(alterado, features.DEFINICIONES.keys())
    pd.testing.assert_series_equal(X.iloc[t], X2.iloc[t])
