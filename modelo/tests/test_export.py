import json

import pandas as pd
import pytest

from puente.export_dataset import DestinoLocal, FuenteCSV, FuenteSQLite, exportar_una_vez

from .conftest import lecturas_sinteticas


class FuenteMemoria:
    def __init__(self, df):
        self.df = df

    def lecturas_desde(self, desde):
        d = self.df.copy()
        d["timestamp"] = pd.to_datetime(d["timestamp"])
        if desde is not None:
            d = d[d["timestamp"] > pd.Timestamp(desde)]
        return d.to_dict("records")


class DestinoQueFalla:
    def subir(self, ruta_local, ruta_destino):
        raise OSError("sin conexión")


def _archivos(d):
    return sorted(p for p in d.rglob("*.csv"))


def test_no_lider_no_exporta(tmp_path):
    r = exportar_una_vez(FuenteMemoria(lecturas_sinteticas(0.1)), lambda: False, DestinoLocal(tmp_path / "hf"),
                         tmp_path / "estado.json")
    assert r == {"exportado": False, "motivo": "no_es_lider"}
    assert not (tmp_path / "hf").exists()


def test_exporta_solo_lecturas_nuevas(tmp_path):
    df = lecturas_sinteticas(0.2)  # 360 lecturas
    destino, estado = DestinoLocal(tmp_path / "hf"), tmp_path / "estado.json"
    fuente = FuenteMemoria(df.iloc[:300])
    r1 = exportar_una_vez(fuente, lambda: True, destino, estado)
    assert r1["exportado"] and r1["lecturas"] == 300
    assert r1["archivo"].startswith("lecturas/2026/10/18/")
    assert exportar_una_vez(fuente, lambda: True, destino, estado)["motivo"] == "sin_lecturas_nuevas"

    fuente.df = df  # llegan 60 lecturas nuevas
    r3 = exportar_una_vez(fuente, lambda: True, destino, estado)
    assert r3["lecturas"] == 60
    archivos = _archivos(tmp_path / "hf")
    assert len(archivos) == 2
    total = pd.concat([pd.read_csv(a) for a in archivos])
    assert len(total) == 360 and total["timestamp"].is_unique
    assert list(total.columns) == list(df.columns)
    assert json.loads(estado.read_text())["ultimo_timestamp"] == df["timestamp"].iloc[-1]


def test_fallo_de_subida_no_avanza_estado(tmp_path):
    estado = tmp_path / "estado.json"
    with pytest.raises(OSError):
        exportar_una_vez(FuenteMemoria(lecturas_sinteticas(0.1)), lambda: True, DestinoQueFalla(), estado)
    assert not estado.exists()  # el próximo ciclo reintenta las mismas lecturas


def test_columnas_faltantes(tmp_path):
    df = lecturas_sinteticas(0.1).drop(columns="luz_lux")
    with pytest.raises(ValueError, match="luz_lux"):
        exportar_una_vez(FuenteMemoria(df), lambda: True, DestinoLocal(tmp_path), tmp_path / "e.json")


def test_fuente_csv_y_entrenamiento_con_lotes_exportados(tmp_path):
    from modelo import features

    csv = tmp_path / "origen.csv"
    lecturas_sinteticas(0.1).to_csv(csv, index=False)
    r = exportar_una_vez(FuenteCSV(csv), lambda: True, DestinoLocal(tmp_path / "hf"), tmp_path / "e.json")
    assert r["exportado"]
    df = features.cargar_csv(_archivos(tmp_path / "hf"))  # el lote exportado es legible por el entrenamiento
    assert len(df) == 180


def test_sqlite_exporta_lecturas_rezagadas_sin_mezclar_fuentes(tmp_path):
    fuente = FuenteSQLite(tmp_path / "backend.sqlite")
    destino = DestinoLocal(tmp_path / "salida")
    estado = tmp_path / "estado.json"
    try:
        fuente.db.guardar_lectura("n1", {"seq": 2, "ts": "2026-12-09T12:01:00Z", "lecturas": {"temp_C": 25}})
        assert exportar_una_vez(fuente, lambda: True, destino, estado)["lecturas"] == 1
        fuente.db.guardar_lectura("n2", {"seq": 1, "ts": "2026-12-09T12:02:00Z", "lecturas": {"temp_C": 30}})
        fuente.db.guardar_lectura("n1", {"seq": 1, "ts": "2026-12-09T12:00:00Z", "lecturas": {"temp_C": 24}})
        fuente.db.guardar_lectura("n1", {
            "seq": 3, "ts": "2026-12-09T12:03:00Z", "simulado": True, "lecturas": {"temp_C": 40},
        })
        assert exportar_una_vez(fuente, lambda: True, destino, estado)["lecturas"] == 1
        total = pd.concat(pd.read_csv(archivo) for archivo in _archivos(tmp_path / "salida"))
        assert set(total["temp_C"]) == {24, 25}
    finally:
        fuente.db.cerrar()
