import pandas as pd
import pytest

from modelo.predict import aplicar_modelo, predecir

from .conftest import modelo_ejemplo

INICIO = pd.Timestamp("2026-10-18 10:00:00")


def _lecturas(segundos: int, temp=25.0, inicio=INICIO):
    ts = pd.date_range(inicio, periods=segundos // 2, freq="2s")
    return pd.DataFrame({"timestamp": ts, "temp_C": temp})


def test_prediccion_ok():
    m = modelo_ejemplo()
    df = _lecturas(120)
    df.loc[df.index[-1], "temp_C"] = 25.2  # última lectura distinta de la media
    ahora = INICIO + pd.Timedelta(seconds=120)
    r = predecir(df, modelo=m, ahora=ahora)
    assert r["estado"] == "ok"
    media = (25.0 * 9 + 25.2) / 10
    esperado = aplicar_modelo(m, media, {"ultima_menos_media": 25.2 - media, "tendencia_1v": media - 25.0})
    assert r["valor_predicho"] == pytest.approx(esperado, abs=1e-4)
    assert r["valor_actual"] == pytest.approx(media, abs=1e-4)
    assert r["unidad"] == "°C" and r["horizonte_s"] == 120 and r["model_version"] == 1
    assert r["timestamp"] == "2026-10-18T10:02:00"
    assert r["timestamp_objetivo"] == "2026-10-18T10:04:00"


def test_datos_desactualizados():
    r = predecir(_lecturas(120), modelo=modelo_ejemplo(), ahora=INICIO + pd.Timedelta(minutes=10))
    assert r["estado"] == "datos_desactualizados" and r["valor_predicho"] is None


def test_sensor_desconectado():
    df = _lecturas(120)
    df.loc[df.index[-30:], "temp_C"] = None  # sin valores válidos en los últimos 60 s
    r = predecir(df, modelo=modelo_ejemplo(), ahora=INICIO + pd.Timedelta(seconds=120))
    assert r["estado"] == "sensor_desconectado" and r["valor_predicho"] is None


def test_columna_ausente_es_sensor_desconectado():
    df = _lecturas(120).drop(columns="temp_C").assign(hum_pct=50)
    r = predecir(df, modelo=modelo_ejemplo(), ahora=INICIO + pd.Timedelta(seconds=120))
    assert r["estado"] == "sensor_desconectado"


def test_datos_insuficientes():
    # Solo 20 s de historia y el modelo requiere 2 ventanas.
    r = predecir(_lecturas(20, inicio=INICIO + pd.Timedelta(seconds=100)), modelo=modelo_ejemplo(),
                 ahora=INICIO + pd.Timedelta(seconds=120))
    assert r["estado"] == "datos_insuficientes" and r["valor_predicho"] is None


def test_ventana_con_pocas_lecturas():
    df = _lecturas(120)
    df = df.drop(df.index[-8:])  # la última ventana queda con 2 lecturas
    r = predecir(df, modelo=modelo_ejemplo(), ahora=INICIO + pd.Timedelta(seconds=120))
    assert r["estado"] == "datos_insuficientes"


def test_sin_datos():
    r = predecir([], modelo=modelo_ejemplo(), ahora=INICIO)
    assert r["estado"] == "sin_datos"


def test_sin_modelo(tmp_path):
    r = predecir(_lecturas(120), ahora=INICIO + pd.Timedelta(seconds=120), directorio_modelo=tmp_path)
    assert r["estado"] == "sin_modelo" and r["valor_predicho"] is None


def test_prediccion_fuera_de_rango():
    m = modelo_ejemplo(intercepto=100.0)
    r = predecir(_lecturas(120), modelo=m, ahora=INICIO + pd.Timedelta(seconds=120))
    assert r["estado"] == "prediccion_invalida" and r["valor_predicho"] is None


def test_ignora_lecturas_posteriores_a_ahora():
    df = pd.concat([_lecturas(120), _lecturas(60, temp=40.0, inicio=INICIO + pd.Timedelta(seconds=200))])
    r = predecir(df, modelo=modelo_ejemplo(), ahora=INICIO + pd.Timedelta(seconds=120))
    assert r["estado"] == "ok" and r["valor_actual"] == pytest.approx(25.0)
