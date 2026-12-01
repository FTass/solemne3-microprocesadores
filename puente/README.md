# Puente

Pendiente: comunicación serial, publicación MQTT, cola local, liderazgo y comunicación con servicios externos. `soleme_captura.py` no estaba disponible en el repositorio recibido para reutilizarlo como base.

## Exportación del dataset a Hugging Face (`export_dataset.py`)

La máquina líder sube cada 10 minutos un CSV con las lecturas nuevas a un repositorio de tipo *dataset* en Hugging Face (`lecturas/AAAA/MM/DD/lecturas_<inicio>_<fin>.csv`), con las mismas columnas que el dataset histórico. El estado (`estado_exportacion.json`) solo avanza después de una subida exitosa. Si una subida falla, esas lecturas se reintentan en el ciclo siguiente.

Interfaces que deben completar otros integrantes (aquí no se implementan):

- **Fuente de lecturas** (backend/SQLite): un objeto con `lecturas_desde(ts) -> list[dict]` que devuelva las lecturas posteriores a `ts`. Mientras tanto se usa `FuenteCSV`.
- **Liderazgo** (clúster): una función `() -> bool`. Mientras tanto se usa `lider_por_entorno` (`PUENTE_ES_LIDER=1`).

```bash
# Prueba local, sin publicar nada:
python -m puente.export_dataset --fuente-csv lecturas.csv --destino-local salida_export --una-vez --forzar-lider
# Hugging Face cada 10 min (requiere HF_TOKEN con permiso de escritura y HF_DATASET_REPO):
python -m puente.export_dataset --fuente-csv lecturas.csv --intervalo 600
```

Antes del primer entrenamiento desde Hugging Face hay que subir una vez el dataset histórico al repositorio (por ejemplo, `hf upload <repo> data/grupo_1_20261018_sensores.csv historico/grupo_1_20261018_sensores.csv --repo-type dataset`). El entrenamiento combina todos los CSV del repositorio y descarta los timestamps repetidos.

Las pruebas están en `modelo/tests/test_export.py`. La subida real a Hugging Face todavía no se ha probado porque no hay credenciales.

## Descarga y validación de decisiones del agente (`consumir_decision.py`)

La máquina líder descarga `decision.json` y `politicas.json` desde el endpoint de Google Drive (o desde la caché local del agente si no hay Internet), valida la orden contra guardarraíles, expiración, idempotencia y prioridad de órdenes manuales (10 min), y publica en:

- `micro/{equipo}/actuador/{actuador}/cmd` (QoS 1, no retenido) cuando la orden física es válida.
- `micro/{equipo}/agente/decision` (QoS 1, no retenido) para informar al backend y dashboard.

```bash
# Prueba local sin Mosquitto:
python -m puente.consumir_decision --solo-local --publicador-local puente/publicaciones.jsonl --forzar-lider --una-vez
```

Las pruebas están en `agente/tests/test_consumir_decision.py`.
