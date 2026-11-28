import json

import numpy as np
import pandas as pd
import pytest

from modelo import features, train
from modelo.download import cargar_modelo
from modelo.predict import aplicar_modelo, predecir


def test_division_sin_cruces_temporales():
    n, h = 1000, 6
    sp = train.dividir_cronologico(n, h)
    i = np.arange(n)
    tr, va, te = i[sp["entrenamiento"]], i[sp["validacion"]], i[sp["prueba"]]
    # La etiqueta de cada fila está en i + h: no debe alcanzar el conjunto siguiente.
    assert tr.max() + h < va.min()
    assert va.max() + h < te.min()
    assert not (set(tr) & set(va) or set(va) & set(te) or set(tr) & set(te))
    assert tr.max() < va.min() < te.min()  # orden cronológico


def test_persistencia_y_metricas():
    class Cero:
        def predict(self, X):
            return np.zeros(len(X))

    y = np.array([0.1, -0.3, 0.0, 0.2])
    r = train.evaluar(Cero(), np.zeros((4, 1)), y)
    assert r["mae_persistencia"] == pytest.approx(0.15)
    assert r["rmse_persistencia"] == pytest.approx(np.sqrt((0.01 + 0.09 + 0.04) / 4))
    assert r["mae_modelo"] == r["mae_persistencia"]


def test_compuerta_estricta():
    assert train.compuerta({"mae_modelo": 0.1, "mae_persistencia": 0.2})
    assert not train.compuerta({"mae_modelo": 0.2, "mae_persistencia": 0.2})
    assert not train.compuerta({"mae_modelo": 0.3, "mae_persistencia": 0.2})


def test_aprobacion_publica_modelo_valido_e_historial(df_sintetico, tmp_path):
    df = features.preparar_lecturas(df_sintetico)
    r = train.ejecutar(df, tmp_path / "pub", tmp_path / "out")
    assert r["compuerta"]["aprobado"], r["metricas_prueba"]
    m = cargar_modelo(tmp_path / "pub")  # valida hash y esquema
    assert m["model_version"] == 1
    assert m["metricas"]["mae_modelo"] < m["metricas"]["mae_persistencia"]
    for campo in ("rmse_modelo", "rmse_persistencia"):
        assert campo in m["metricas"]
    assert (tmp_path / "pub" / "historial" / "model_v1.json").exists()
    # Segunda aprobación: nueva versión y el historial conserva ambas.
    r2 = train.ejecutar(df, tmp_path / "pub", tmp_path / "out")
    assert r2["model_version"] == 2
    lineas = (tmp_path / "pub" / "historial.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["model_version"] for x in lineas] == [1, 2]
    registro = (tmp_path / "out" / "registro_entrenamientos.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(registro) == 2


def _forzar_rechazo(monkeypatch):
    original = train.entrenar

    def entrenar_peor(*a, **k):
        res = original(*a, **k)
        res["metricas"]["mae_modelo"] = res["metricas"]["mae_persistencia"]  # empate -> rechazo
        return res

    monkeypatch.setattr(train, "entrenar", entrenar_peor)


def test_rechazo_conserva_modelo_anterior(df_sintetico, tmp_path, monkeypatch):
    df = features.preparar_lecturas(df_sintetico)
    train.ejecutar(df, tmp_path / "pub", tmp_path / "out")
    antes = (tmp_path / "pub" / "model.json").read_bytes()
    _forzar_rechazo(monkeypatch)
    r = train.ejecutar(df, tmp_path / "pub", tmp_path / "out")
    assert not r["publicado"] and not r["compuerta"]["aprobado"]
    assert "Se conserva el modelo v1" in r["mensaje"]
    assert (tmp_path / "pub" / "model.json").read_bytes() == antes
    resultado = json.loads((tmp_path / "out" / "resultado.json").read_text(encoding="utf-8"))
    assert resultado["compuerta"]["aprobado"] is False
    assert "mae_modelo" in resultado["metricas_prueba"] and "mae_persistencia" in resultado["metricas_prueba"]


def test_rechazo_sin_modelo_previo(df_sintetico, tmp_path, monkeypatch):
    _forzar_rechazo(monkeypatch)
    r = train.ejecutar(features.preparar_lecturas(df_sintetico), tmp_path / "pub", tmp_path / "out")
    assert "no dispone de un modelo aprobado" in r["mensaje"]
    assert not (tmp_path / "pub" / "model.json").exists()


def test_inferencia_json_igual_a_modelo_entrenado(df_sintetico, tmp_path):
    df = features.preparar_lecturas(df_sintetico)
    res = train.entrenar(df)
    train.publicar(train.construir_model_json(res, 1, len(df)), tmp_path)
    m = cargar_modelo(tmp_path)

    v = features.agregar_ventanas(df, m["variable_objetivo"])
    X = features.construir_variables(v, m["variables_entrada"]).dropna()
    esperado = v.loc[X.index, "media"].to_numpy() + res["estimador"].predict(X.to_numpy())
    desde_json = np.array([
        aplicar_modelo(m, v.loc[t, "media"], X.loc[t].to_dict()) for t in X.index
    ])
    np.testing.assert_allclose(desde_json, esperado, atol=1e-9)

    # Mismo resultado a través de predecir() con lecturas crudas.
    t = X.index[500]
    ahora = t + pd.Timedelta(seconds=m["ventana_s"])
    r = predecir(df_sintetico, modelo=m, ahora=ahora)
    assert r["estado"] == "ok"
    assert r["valor_predicho"] == pytest.approx(esperado[500], abs=1e-4)
    assert r["valor_actual"] == pytest.approx(v.loc[t, "media"], abs=1e-4)
