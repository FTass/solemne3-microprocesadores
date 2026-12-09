import pytest

from modelo.download import ModeloInvalido, actualizar_modelo, cargar_modelo, validar_modelo

from .conftest import modelo_ejemplo, serializar


def test_modelo_valido():
    contenido, h = serializar(modelo_ejemplo())
    assert validar_modelo(contenido, h)["model_version"] == 1


def test_hash_no_coincide():
    contenido, h = serializar(modelo_ejemplo())
    alterado = contenido.replace(b'"intercepto": 0.01', b'"intercepto": 9.99')
    with pytest.raises(ModeloInvalido, match="SHA-256"):
        validar_modelo(alterado, h)
    with pytest.raises(ModeloInvalido):
        validar_modelo(contenido, "no-es-un-hash")


@pytest.mark.parametrize("cambios", [
    {"schema_version": "9.9"},
    {"coeficientes": [1.0]},
    {"coeficientes": [1.0, float("nan")]},
    {"variables_entrada": ["inventada", "tendencia_1v"]},
    {"horizonte_s": 100},
    {"model_version": "1"},
    {"metricas": {"mae_modelo": 0.03, "mae_persistencia": 0.03, "rmse_modelo": 1, "rmse_persistencia": 1}},
])
def test_esquema_invalido(cambios):
    contenido, h = serializar(modelo_ejemplo(**cambios))
    with pytest.raises(ModeloInvalido):
        validar_modelo(contenido, h)


def test_falta_campo():
    m = modelo_ejemplo()
    del m["intercepto"]
    contenido, h = serializar(m)
    with pytest.raises(ModeloInvalido, match="intercepto"):
        validar_modelo(contenido, h)


def _servidor(archivos: dict):
    def descargar(url, token, timeout):
        nombre = url.rsplit("/", 1)[1]
        if nombre not in archivos:
            raise OSError("404")
        return archivos[nombre]
    return descargar


def test_descarga_valida_reemplaza(dir_modelo_valido):
    contenido, h = serializar(modelo_ejemplo(model_version=2))
    r = actualizar_modelo("https://x", dir_modelo_valido,
                          descargar=_servidor({"model.json": contenido, "model.sha256": h.encode()}))
    assert r["actualizado"] and r["modelo_vigente"] == 2 and r["anterior"] == 1
    assert cargar_modelo(dir_modelo_valido)["model_version"] == 2


@pytest.mark.parametrize("caso", ["hash_malo", "red", "esquema"])
def test_descarga_fallida_conserva_modelo_anterior(dir_modelo_valido, caso):
    antes = (dir_modelo_valido / "model.json").read_bytes()
    contenido, h = serializar(modelo_ejemplo(model_version=2))
    if caso == "hash_malo":
        archivos = {"model.json": contenido + b" ", "model.sha256": h.encode()}
    elif caso == "red":
        archivos = {"model.json": contenido}  # falta el hash -> error de red
    else:
        c2, h2 = serializar(modelo_ejemplo(model_version=2, coeficientes=[1.0]))
        archivos = {"model.json": c2, "model.sha256": h2.encode()}
    r = actualizar_modelo("https://x", dir_modelo_valido, descargar=_servidor(archivos))
    assert not r["actualizado"]
    assert r["modelo_vigente"] == 1 and "conserva" in r["mensaje"]
    assert (dir_modelo_valido / "model.json").read_bytes() == antes
    assert cargar_modelo(dir_modelo_valido)["model_version"] == 1


def test_descarga_fallida_sin_modelo_previo(tmp_path):
    r = actualizar_modelo("https://x", tmp_path, descargar=_servidor({}))
    assert not r["actualizado"] and r["modelo_vigente"] is None
    assert "no dispone de un modelo aprobado" in r["mensaje"]


def test_cache_atomica_conserva_version_si_el_servidor_retrocede(dir_modelo_valido):
    def servidor(version):
        contenido, hash_texto = serializar(modelo_ejemplo(model_version=version))
        return _servidor({"model.json": contenido, "model.sha256": hash_texto.encode()})

    nuevo = actualizar_modelo("https://x", dir_modelo_valido, descargar=servidor(2), cache_atomica=True)
    assert nuevo["modelo_vigente"] == 2
    rechazado = actualizar_modelo("https://x", dir_modelo_valido, descargar=servidor(1), cache_atomica=True)
    assert not rechazado["actualizado"]
    assert cargar_modelo(dir_modelo_valido)["model_version"] == 2
