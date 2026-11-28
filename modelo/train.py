"""Entrenamiento, evaluación contra persistencia y compuerta de publicación.

Flujo:
1. Carga y limpia los datos; agrupa la variable objetivo en ventanas de 20 s.
2. Divide cronológicamente la grilla de ventanas en entrenamiento (60 %),
   validación (20 %) y prueba (20 %). Se descartan las filas cuya etiqueta
   futura cae en el conjunto siguiente.
3. Elige algoritmo y variables de entrada solo con validación.
4. Reentrena con entrenamiento + validación y evalúa una única vez en prueba.
5. Compuerta: publica model.json solo si MAE_modelo < MAE_persistencia en prueba.

Uso:
    python -m modelo.train --datos data/grupo_1_20261018_sensores.csv
    python -m modelo.train --datos data/*.csv --explorar     # compara variables y horizontes
"""

from __future__ import annotations

import argparse
import glob
import json
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression, QuantileRegressor

from modelo import features
from modelo.download import (
    DIR_MODELO,
    ModeloInvalido,
    cargar_modelo,
    instalar_modelo,
    texto_hash,
)

VERSION_ESQUEMA = "1.0"
DIR_SALIDA = Path(__file__).resolve().parent / "salida"

# Configuración seleccionada (ver README, sección "Selección").
VARIABLE = "temp_C"
UNIDADES = {"temp_C": "°C", "hum_pct": "%", "luz_lux": "lux"}
HORIZONTE_S = 120
ANTIGUEDAD_MAXIMA_S = 60
FRACCIONES = (0.6, 0.2, 0.2)

CANDIDATOS_ENTRADA = [
    ["tendencia_1v", "tendencia_3v", "tendencia_15v"],
    ["ultima_menos_media"],
    ["ultima_menos_media", "tendencia_1v"],
    ["ultima_menos_media", "tendencia_1v", "tendencia_3v"],
    ["ultima_menos_media", "tendencia_1v", "tendencia_3v", "tendencia_15v"],
]
ALGORITMOS = {
    # Mínimos cuadrados ordinarios.
    "regresion_lineal": lambda: LinearRegression(),
    # Regresión lineal por mínima desviación absoluta (mediana condicional):
    # optimiza directamente la métrica principal (MAE).
    "regresion_lineal_lad": lambda: QuantileRegressor(quantile=0.5, alpha=0.0, solver="highs"),
}
TOLERANCIA_SIMPLICIDAD = 0.01  # se prefiere el candidato más simple si está a <1 % del mejor MAE


def mae(y, p) -> float:
    return float(np.mean(np.abs(np.asarray(y) - np.asarray(p))))


def rmse(y, p) -> float:
    return float(np.sqrt(np.mean((np.asarray(y) - np.asarray(p)) ** 2)))


def dividir_cronologico(n: int, horizonte_ventanas: int, fracciones=FRACCIONES) -> dict:
    """Máscaras por posición en la grilla de ventanas.

    Una fila i usa entradas de ventanas <= i y su etiqueta está en i + h. Para
    que ninguna etiqueta cruce al conjunto siguiente, entrenamiento y
    validación terminan h ventanas antes del límite.
    """
    a = int(n * fracciones[0])
    b = int(n * (fracciones[0] + fracciones[1]))
    h = horizonte_ventanas
    i = np.arange(n)
    return {
        "entrenamiento": i < a - h,
        "validacion": (i >= a) & (i < b - h),
        "prueba": i >= b,
        "limites": (a, b),
    }


def preparar_matriz(ventanas: pd.DataFrame, entradas: list[str], h: int):
    X = features.construir_variables(ventanas, features.DEFINICIONES.keys())[entradas]
    y = features.objetivo_futuro(ventanas, h)
    validas = X.notna().all(axis=1).to_numpy() & y.notna().to_numpy()
    return X, y, validas


def evaluar(modelo, X, y, X_ref=None) -> dict:
    p = modelo.predict(X)
    r = {
        "mae_modelo": mae(y, p),
        "mae_persistencia": mae(y, np.zeros(len(y))),
        "rmse_modelo": rmse(y, p),
        "rmse_persistencia": rmse(y, np.zeros(len(y))),
        "n": int(len(y)),
    }
    if X_ref is not None:  # referencia adicional: "la última lectura cruda permanece constante"
        r["mae_persistencia_ultima_lectura"] = mae(y, X_ref)
        r["rmse_persistencia_ultima_lectura"] = rmse(y, X_ref)
    return r


def ajustar(nombre: str, X, y):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ALGORITMOS[nombre]().fit(X.to_numpy(), y.to_numpy())


def seleccionar(ventanas: pd.DataFrame, h: int) -> tuple[list[dict], dict]:
    """Ajusta cada candidato en entrenamiento y lo evalúa en validación."""
    n = len(ventanas)
    sp = dividir_cronologico(n, h)
    resultados = []
    for entradas in CANDIDATOS_ENTRADA:
        X, y, validas = preparar_matriz(ventanas, entradas, h)
        tr, va = sp["entrenamiento"] & validas, sp["validacion"] & validas
        for nombre in ALGORITMOS:
            m = ajustar(nombre, X[tr], y[tr])
            r = evaluar(m, X[va].to_numpy(), y[va].to_numpy())
            resultados.append({"algoritmo": nombre, "entradas": entradas, **r})
    mejor_mae = min(r["mae_modelo"] for r in resultados)
    aceptables = [r for r in resultados if r["mae_modelo"] <= mejor_mae * (1 + TOLERANCIA_SIMPLICIDAD)]
    # Entre los aceptables: menos ventanas requeridas, menos variables, luego menor MAE.
    elegido = min(
        aceptables,
        key=lambda r: (
            max(features.VENTANAS_REQUERIDAS[v] for v in r["entradas"]),
            len(r["entradas"]),
            r["mae_modelo"],
        ),
    )
    return resultados, elegido


def entrenar(df: pd.DataFrame, variable: str = VARIABLE, horizonte_s: int = HORIZONTE_S) -> dict:
    """Ejecuta selección + evaluación final y devuelve el candidato y sus métricas."""
    ventana = features.VENTANA_S
    if horizonte_s % ventana:
        raise ValueError("El horizonte debe ser múltiplo de la ventana")
    h = horizonte_s // ventana
    ventanas = features.agregar_ventanas(df, variable, ventana, features.MIN_LECTURAS_VENTANA)
    seleccion, elegido = seleccionar(ventanas, h)

    entradas = elegido["entradas"]
    X, y, validas = preparar_matriz(ventanas, entradas, h)
    sp = dividir_cronologico(len(ventanas), h)
    # Entrenamiento final: entrenamiento + validación, sin etiquetas que crucen a prueba.
    a, b = sp["limites"]
    final = (np.arange(len(ventanas)) < b - h) & validas
    te = sp["prueba"] & validas
    modelo = ajustar(elegido["algoritmo"], X[final], y[final])
    ref = X.loc[te, "ultima_menos_media"].to_numpy() if "ultima_menos_media" in X else (
        (ventanas["ultima"] - ventanas["media"])[te].to_numpy()
    )
    metricas = evaluar(modelo, X[te].to_numpy(), y[te].to_numpy(), X_ref=ref)
    idx = ventanas.index
    return {
        "variable": variable,
        "horizonte_s": horizonte_s,
        "horizonte_ventanas": h,
        "algoritmo": elegido["algoritmo"],
        "entradas": entradas,
        "coeficientes": [float(c) for c in np.ravel(modelo.coef_)],
        "intercepto": float(np.ravel([modelo.intercept_])[0]),
        "estimador": modelo,
        "metricas": metricas,
        "seleccion": [{k: v for k, v in r.items()} for r in seleccion],
        "elegido_validacion": elegido,
        "calidad": features.resumen_ventanas(ventanas),
        "particion": {
            "entrenamiento_final": [str(idx[0]), str(idx[b - h - 1])],
            "seleccion_entrenamiento": [str(idx[0]), str(idx[a - h - 1])],
            "seleccion_validacion": [str(idx[a]), str(idx[b - h - 1])],
            "prueba": [str(idx[b]), str(idx[-1])],
            "n_entrenamiento_final": int(final.sum()),
            "n_prueba": int(te.sum()),
        },
    }


def construir_model_json(res: dict, version: int, n_registros: int) -> dict:
    var = res["variable"]
    met = res["metricas"]
    return {
        "schema_version": VERSION_ESQUEMA,
        "model_version": version,
        "fecha_entrenamiento": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "algoritmo": res["algoritmo"],
        "variable_objetivo": var,
        "unidad": UNIDADES.get(var, ""),
        "horizonte_s": res["horizonte_s"],
        "horizonte_ventanas": res["horizonte_ventanas"],
        "ventana_s": features.VENTANA_S,
        "min_lecturas_ventana": features.MIN_LECTURAS_VENTANA,
        "intervalo_muestreo_s": 2,
        "tipo_objetivo": "cambio",
        "formula": "valor_predicho = valor_actual + intercepto + sum(coeficientes[i] * variables_entrada[i])",
        "valor_actual": "media de la última ventana completa de la variable objetivo",
        "variables_entrada": res["entradas"],
        "definiciones": {v: features.DEFINICIONES[v] for v in res["entradas"]},
        "ventanas_requeridas": max(features.VENTANAS_REQUERIDAS[v] for v in res["entradas"]),
        "coeficientes": res["coeficientes"],
        "intercepto": res["intercepto"],
        "rango_valido": list(features.RANGOS_VALIDOS[var]),
        "antiguedad_maxima_s": ANTIGUEDAD_MAXIMA_S,
        "metricas": {
            "conjunto": "prueba",
            "mae_modelo": met["mae_modelo"],
            "mae_persistencia": met["mae_persistencia"],
            "rmse_modelo": met["rmse_modelo"],
            "rmse_persistencia": met["rmse_persistencia"],
            "mae_persistencia_ultima_lectura": met.get("mae_persistencia_ultima_lectura"),
            "n_prueba": met["n"],
        },
        "compuerta": {"condicion": "mae_modelo < mae_persistencia", "aprobado": True},
        "datos": {"registros": n_registros, **res["calidad"], "particion": res["particion"]},
    }


def version_vigente(directorio: Path) -> int | None:
    try:
        return cargar_modelo(directorio)["model_version"]
    except ModeloInvalido:
        return None


def compuerta(metricas: dict) -> bool:
    return metricas["mae_modelo"] < metricas["mae_persistencia"]


def publicar(modelo_json: dict, directorio: Path) -> Path:
    """Valida e instala model.json + model.sha256 y guarda una copia en historial/."""
    contenido = (json.dumps(modelo_json, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    hash_texto = texto_hash(contenido)
    instalar_modelo(contenido, hash_texto, directorio)  # valida antes de reemplazar
    hist = directorio / "historial"
    hist.mkdir(parents=True, exist_ok=True)
    v = modelo_json["model_version"]
    (hist / f"model_v{v}.json").write_bytes(contenido)
    (hist / f"model_v{v}.sha256").write_text(hash_texto.replace(" model.json", f" model_v{v}.json"), encoding="utf-8")
    with open(directorio / "historial.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "model_version": v,
            "fecha_entrenamiento": modelo_json["fecha_entrenamiento"],
            "variable_objetivo": modelo_json["variable_objetivo"],
            "horizonte_s": modelo_json["horizonte_s"],
            "mae_modelo": modelo_json["metricas"]["mae_modelo"],
            "mae_persistencia": modelo_json["metricas"]["mae_persistencia"],
            "sha256": hash_texto.split()[0],
        }, ensure_ascii=False) + "\n")
    return directorio / "model.json"


def ejecutar(df: pd.DataFrame, dir_publicado: Path, dir_salida: Path,
             variable: str = VARIABLE, horizonte_s: int = HORIZONTE_S) -> dict:
    res = entrenar(df, variable, horizonte_s)
    met = res["metricas"]
    aprobado = compuerta(met)
    anterior = version_vigente(dir_publicado)
    resultado = {
        "fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "variable": variable,
        "horizonte_s": horizonte_s,
        "algoritmo": res["algoritmo"],
        "entradas": res["entradas"],
        "coeficientes": res["coeficientes"],
        "intercepto": res["intercepto"],
        "metricas_prueba": met,
        "metricas_validacion_elegido": {k: res["elegido_validacion"][k] for k in ("mae_modelo", "mae_persistencia", "rmse_modelo", "rmse_persistencia", "n")},
        "particion": res["particion"],
        "calidad": res["calidad"],
        "compuerta": {"condicion": "mae_modelo < mae_persistencia", "aprobado": aprobado},
        "modelo_anterior": anterior,
    }
    if aprobado:
        version = (anterior or 0) + 1
        mj = construir_model_json(res, version, int(len(df)))
        publicar(mj, dir_publicado)
        resultado["publicado"] = True
        resultado["model_version"] = version
        resultado["mensaje"] = f"Modelo v{version} aprobado y publicado"
    else:
        resultado["publicado"] = False
        resultado["model_version"] = anterior
        resultado["mensaje"] = (
            "RECHAZADO: el modelo no supera a la persistencia. "
            + (f"Se conserva el modelo v{anterior}." if anterior else "El sistema no dispone de un modelo aprobado.")
        )
    dir_salida.mkdir(parents=True, exist_ok=True)
    (dir_salida / "resultado.json").write_text(json.dumps(resultado, indent=2, ensure_ascii=False), encoding="utf-8")
    with open(dir_salida / "registro_entrenamientos.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(resultado, ensure_ascii=False) + "\n")
    resultado["seleccion"] = res["seleccion"]
    return resultado


def explorar(df: pd.DataFrame, variables=("luz_lux", "temp_C", "hum_pct"), horizontes=(20, 60, 120, 300)) -> pd.DataFrame:
    """Compara, solo en validación, el mejor candidato de cada variable y horizonte."""
    filas = []
    for var in variables:
        ventanas = features.agregar_ventanas(df, var)
        for hs in horizontes:
            sel, el = seleccionar(ventanas, hs // features.VENTANA_S)
            sin_ultima = min((r for r in sel if "ultima_menos_media" not in r["entradas"]), key=lambda r: r["mae_modelo"])
            filas.append({
                "variable": var, "horizonte_s": hs, "algoritmo": el["algoritmo"],
                "entradas": "+".join(el["entradas"]),
                "mae_modelo": el["mae_modelo"], "mae_persistencia": el["mae_persistencia"],
                "mejora_%": 100 * (1 - el["mae_modelo"] / el["mae_persistencia"]),
                "mejora_solo_tendencias_%": 100 * (1 - sin_ultima["mae_modelo"] / sin_ultima["mae_persistencia"]),
            })
    return pd.DataFrame(filas)


def _imprimir(resultado: dict) -> None:
    m = resultado["metricas_prueba"]
    print("== Selección (validación) ==")
    for r in resultado["seleccion"]:
        print(f"  {r['algoritmo']:22} {'+'.join(r['entradas']):60} MAE={r['mae_modelo']:.5f} (persist. {r['mae_persistencia']:.5f})")
    print(f"== Elegido: {resultado['algoritmo']} con {resultado['entradas']}")
    print(f"   coeficientes={resultado['coeficientes']} intercepto={resultado['intercepto']}")
    print(f"== Prueba final ({m['n']} ventanas, {resultado['particion']['prueba'][0]} -> {resultado['particion']['prueba'][1]})")
    print(f"   MAE  modelo={m['mae_modelo']:.5f}  persistencia={m['mae_persistencia']:.5f}")
    print(f"   RMSE modelo={m['rmse_modelo']:.5f}  persistencia={m['rmse_persistencia']:.5f}")
    if "mae_persistencia_ultima_lectura" in m:
        print(f"   (referencia adicional) MAE persistencia de la última lectura cruda={m['mae_persistencia_ultima_lectura']:.5f}")
    print(f"== Compuerta {resultado['compuerta']['condicion']}: {'APROBADO' if resultado['compuerta']['aprobado'] else 'RECHAZADO'}")
    print(f"   {resultado['mensaje']}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--datos", nargs="+", required=True, help="CSV o patrones glob")
    p.add_argument("--variable", default=VARIABLE)
    p.add_argument("--horizonte", type=int, default=HORIZONTE_S)
    p.add_argument("--publicado", default=str(DIR_MODELO))
    p.add_argument("--salida", default=str(DIR_SALIDA))
    p.add_argument("--explorar", action="store_true", help="Solo compara variables y horizontes (no publica)")
    a = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    rutas = sorted({r for patron in a.datos for r in (glob.glob(patron, recursive=True) or [patron])})
    df = features.cargar_csv(rutas)
    print(f"Datos: {len(rutas)} archivo(s), {len(df)} registros, {df['timestamp'].min()} -> {df['timestamp'].max()}")
    if a.explorar:
        pd.set_option("display.width", 200)
        print(explorar(df).round(5).to_string(index=False))
        return 0
    resultado = ejecutar(df, Path(a.publicado), Path(a.salida), a.variable, a.horizonte)
    _imprimir(resultado)
    return 0


if __name__ == "__main__":
    sys.exit(main())
