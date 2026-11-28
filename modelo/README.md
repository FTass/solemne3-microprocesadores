# Modelo predictivo

Predice la **temperatura (`temp_C`) a 120 s** con una regresión lineal ajustada por mínima desviación absoluta (LAD). Se compara contra la persistencia y solo se publica `model.json` si `MAE_modelo < MAE_persistencia`. Isolation Forest no se reutiliza.

> **Estado provisional.** Con el dataset actual, ningún modelo lineal supera de forma útil a la persistencia. El modelo aprobado gana un 6,6 % en MAE, pero frente a la referencia más exigente (suponer que la **última lectura cruda** se mantiene) la diferencia es casi nula. Ver [Limitaciones](#limitaciones).

## Archivos

| Archivo | Función |
|---|---|
| `features.py` | Carga, validación, ventanas de 20 s y variables de entrada (comunes a entrenamiento e inferencia) |
| `train.py` | Selección en validación, evaluación en prueba, compuerta, publicación e historial |
| `predict.py` | Inferencia usando solo `model.json` |
| `download.py` | Validación (esquema + SHA-256), actualización segura del modelo, descarga del dataset desde Hugging Face |
| `publicado/` | `model.json`, `model.sha256`, `historial/` y `historial.jsonl` de las versiones aprobadas |
| `salida/` | Resultado del último entrenamiento y registro de todos, aprobados o rechazados (no versionado) |
| `tests/` | Pruebas automáticas (pytest) |

## Instalación

```bash
python -m venv .venv
.venv/Scripts/activate        # Windows (Linux/macOS: source .venv/bin/activate)
pip install -r modelo/requirements.txt
```

Todos los comandos se ejecutan desde la raíz del repositorio.

## Uso

```bash
python -m pytest modelo/tests -q                                          # pruebas
python -m modelo.train --datos data/grupo_1_20261018_sensores.csv          # entrenar + compuerta
python -m modelo.train --datos "data/*.csv" --explorar                     # comparar variables y horizontes
python -m modelo.predict lecturas_recientes.csv                            # predicción desde un CSV
python -m modelo.download modelo --repo-hf usuario/solemne3-modelo         # descargar y validar el modelo
python -m modelo.download dataset --repo usuario/solemne3-lecturas         # descargar dataset (HF)
```

Desde otro componente (backend o agente):

```python
from modelo.predict import predecir

r = predecir(lecturas)  # lista de dicts con "timestamp" y "temp_C"; basta una ventana completa de 20 s
# {"estado": "ok", "valor_actual": 26.7, "valor_predicho": 26.7, "unidad": "°C", "horizonte_s": 120,
#  "timestamp": "2026-10-21T12:22:40", "timestamp_objetivo": "2026-10-21T12:24:40", "model_version": 1, ...}
if r["estado"] == "ok" and r["valor_predicho"] > UMBRAL:
    encender_led()
```

Estados degradados (siempre con `valor_predicho = None`): `sin_modelo`, `sin_datos`, `datos_desactualizados` (no hay lecturas en los últimos 60 s), `sensor_desconectado` (lecturas recientes sin temperatura válida), `datos_insuficientes` (la última ventana tiene menos de 5 lecturas válidas) y `prediccion_invalida`.

## Análisis exploratorio (dataset `grupo_1_20261018_sensores.csv`)

- 151.457 registros, 7 columnas, desde el 18-10-2026 00:04:30 hasta el 21-10-2026 12:22:37 (3 d 12 h).
- Sin valores nulos, filas duplicadas ni timestamps repetidos; orden cronológico correcto.
- Intervalo entre lecturas: 2 s (150.875 casos), 3 s (578) y 1 s (3). No hay huecos mayores a 3 s. En ventanas de 20 s hay 15.175 ventanas con 9,98 lecturas de media y ninguna con datos insuficientes.

| Variable | Media | Mín | Mediana | Máx | Observaciones |
|---|---|---|---|---|---|
| temp_C | 25,28 | 22,2 | 25,3 | 29,8 | resolución de 0,1 °C, cambios lentos con ciclo diario |
| hum_pct | 48,25 | 32 | 49 | 57 | valores enteros (26 distintos) |
| luz_lux | 59,5 | 0 | 5 | 6.745 | 36 % de ceros (noche), saltos bruscos por luces o sol |
| dist_cm | 193,7 | −1 | 195,7 | 456,2 | 12 lecturas `-1` (inválidas); casi constante (~196 cm) |
| bpm | 152 | 0 | 211 | 238 | 25 % ceros y 59 % sobre 200: no representativo, **excluido** |

## Selección

Se evaluaron luminosidad, temperatura y humedad a 20, 60, 120 y 300 s, con regresión lineal (mínimos cuadrados) y regresión lineal LAD. Las entradas usan solo el historial del propio sensor: la última lectura de la ventana menos su media, y tendencias de 1, 3 y 15 ventanas. Ridge no se probó porque hay pocas variables, sin colinealidad problemática, y miles de muestras.

Hallazgos (validación y cuatro cortes cronológicos adicionales):

1. **Mínimos cuadrados pierde siempre contra la persistencia.** Entre el 70 % y el 95 % de los cambios a futuro son cero por la cuantización, por lo que minimizar el error cuadrático no minimiza el MAE. LAD optimiza directamente el MAE.
2. **Luminosidad:** en validación mejora hasta un 32 % a 60 s, pero en prueba empeora (MAE 7,60 frente a 5,95 de la persistencia a 60 s, y 10,79 frente a 8,07 a 120 s). Los saltos de luz dependen de eventos (luces, nubes) que el historial no anticipa. Se descarta.
3. **Temperatura y humedad:** las tendencias no aportan nada (LAD les asigna coeficiente 0). Toda la mejora proviene de la última lectura dentro de la ventana. A 60 s el modelo resultante es exactamente "la última lectura" (coeficiente 1,0), así que también se descarta.
4. **Temperatura a 120 s:** es la opción elegida. El modelo `Δ = 1,4167 · (última lectura − media de la ventana)` extrapola la tendencia más reciente. Supera a la persistencia de manera consistente (5–8 % en todos los cortes), no se reduce a una referencia trivial, depende de un solo sensor y necesita solo la última ventana de 20 s. La temperatura también sirve para decidir el LED, por ejemplo con una alerta anticipada de sobretemperatura.

## Resultados del modelo publicado (v1)

Partición cronológica 60/20/20 sobre la grilla de ventanas. Se descartan las filas cuya etiqueta cae en el conjunto siguiente. La selección usa solo entrenamiento y validación. El modelo final se reentrena con entrenamiento + validación y se evalúa una única vez en prueba (20-10 19:31 → 21-10 12:22, 3.029 ventanas).

| Prueba | Modelo LAD | Persistencia (media de la ventana) | Persistencia (última lectura) |
|---|---|---|---|
| MAE (°C) | **0,02034** | 0,02177 | 0,02040 |
| RMSE (°C) | **0,08257** | 0,08578 | — |

Compuerta `MAE_modelo < MAE_persistencia`: **APROBADO** (v1).

## Formato de `model.json`

`schema_version`, `model_version`, `fecha_entrenamiento`, `algoritmo`, `variable_objetivo`, `unidad`, `horizonte_s`, `horizonte_ventanas`, `ventana_s`, `min_lecturas_ventana`, `intervalo_muestreo_s`, `variables_entrada` (en orden), `definiciones`, `ventanas_requeridas`, `coeficientes`, `intercepto`, `rango_valido`, `antiguedad_maxima_s`, `metricas` (MAE y RMSE del modelo y de la persistencia) y `datos` (rangos de la partición).

Inferencia: `valor_predicho = valor_actual + intercepto + Σ coeficientes[i] · x[i]`, donde `valor_actual` es la media de la última ventana completa de 20 s. `model.sha256` sigue el formato de `sha256sum` (`sha256sum -c model.sha256`).

Un modelo solo se usa si coincide el hash, el esquema es válido y sus métricas cumplen la compuerta. Si una descarga o una validación falla, se conserva el último modelo válido. Si no existe ninguno, el sistema informa que no dispone de un modelo aprobado.

## GitHub Actions

`.github/workflows/entrenamiento.yml` (ejecución manual, `workflow_dispatch`):

1. Instala las dependencias y ejecuta las pruebas.
2. Obtiene el dataset desde Hugging Face (`fuente=huggingface`, requiere la variable `HF_DATASET_REPO`) o usa los CSV versionados en `data/` (`fuente=local`, solo desarrollo).
3. Entrena, aplica la compuerta y muestra las métricas en el registro y en el resumen de la ejecución. Guarda los registros como artefacto.
4. Solo si el modelo se aprueba: hace commit de `modelo/publicado/` (historial en `historial/` y en git). Además, si existen `HF_MODEL_REPO` y el secreto `HF_TOKEN`, lo sube a Hugging Face.

Un rechazo no hace fallar el workflow: se registra en el log y el modelo anterior no se modifica.

## Limitaciones

- La ventaja del modelo es pequeña en términos absolutos (≈0,0014 °C, bajo la resolución de 0,1 °C del sensor) y casi nula frente a la persistencia de la última lectura cruda. Antes del informe, el grupo debe decidir si la acepta así o si recolecta datos con más variación (por ejemplo, con calefacción, ventilación o exposición al sol).
- Solo hay 3,5 días de datos de una sala, así que los resultados pueden cambiar con datos nuevos. La compuerta protege contra publicar un modelo peor.
- El reloj de la máquina que llama a `predecir` debe estar sincronizado con el de las lecturas (timestamps locales sin zona horaria).
