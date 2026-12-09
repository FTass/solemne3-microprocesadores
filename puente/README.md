# Puente

## Clúster, elección de líder y modo degradado (`lider.py`)

Coordina el liderazgo entre la Raspberry Pi (`raspi`, prioridad `100`) y el PC (`pc`, prioridad `50`) sobre el tópico retenido `micro/eq07/cluster/lider` (QoS 1, TLS):

- El líder emite un latido retenido cada **5 s**.
- Si el respaldo pasa **15 s** sin recibir latidos nuevos, incrementa `termino` y asume automáticamente (< 30 s en la Prueba de Caos 2).
- **Reincorporación y anti-split-brain:** al volver tras una caída, la máquina arranca en observación y queda como respaldo si ya hay un líder sano; si una partición temporal del bridge generó dos líderes, al reconectar desempatan de forma determinista por `(termino, prioridad, maquina_id)` y el de menor rango cede de inmediato.
- **Modo degradado:** observa `micro/eq07/nodo/+/estado` y la conexión con el broker local para reportar si algún nodo (`n1`/`n2`) está `offline` o sin reporte.
- Persiste el estado local en `puente/datos/estado_lider.json`, consultado automáticamente por `export_dataset.py` y `consumir_decision.py` mediante `crear_verificador_lider()`.

```bash
.venv/bin/python -m puente.lider --maquina raspi    # en la Raspberry Pi
.venv/bin/python -m puente.lider --maquina pc       # en el PC de respaldo
```

### Servicios para Raspberry Pi y PC (`puente/servicios/`)

- Plantillas `systemd`: `eq07-puente@.service`, `eq07-lider.service`, `eq07-exportador.service`, `eq07-consumidor-agente.service`.
- Instalador rápido en Linux/Raspberry Pi:
  ```bash
  puente/servicios/instalar_servicios.sh --rol raspi --dry-run   # previsualizar
  sudo puente/servicios/instalar_servicios.sh --rol raspi        # instalar y activar (o --rol pc)
  ```
- Arranque local en PC sin `systemd`: `puente/servicios/iniciar_pc_local.sh [--simulado]`.

## Puente serie → MQTT (`soleme_captura.py`)

Adaptado del `soleme_captura.py` de la Solemne 2. Lee las tramas del Arduino por USB, marca con `null` las lecturas
NaN o fuera de rango, agrega `ts` (UTC) y `seq`, guarda cada mensaje en una cola SQLite y lo publica
en `micro/eq07/nodo/{id}/telemetria` con QoS 1. Si el broker no responde, reenvía en orden al volver.
Publica el estado del nodo retenido, con Last Will. Si el nodo tiene LED, valida las órdenes de
`actuador/led/cmd` antes de mandarlas al Arduino.

```bash
.venv/bin/python -m puente.soleme_captura --nodo n1            # Arduino A en la Raspberry
.venv/bin/python -m puente.soleme_captura --nodo n2            # Arduino B en el PC
.venv/bin/python -m puente.simulador                           # n1 y n2 desde el CSV histórico
```

El mapeo de campos, los rangos de la hoja de datos de cada sensor y los límites de las órdenes están en
`config.toml`. Las contraseñas van en el `.env`. El puente se conecta al broker por TLS (8883) y necesita
`broker/certs/ca.crt`. Para levantar el broker, ver `broker/README.md`.

Formato serie para el firmware del nodo con LED, una línea JSON por mensaje (detalle en `ordenes.py`):

- PC → Arduino, orden: `{"id":"eq07-20261201T1016","accion":"encender","duracion_s":120,"ttl_s":284}`.
  El Arduino la descarta si `ttl_s <= 0` o si el `id` es igual al de la última orden que aplicó.
- PC → Arduino, latido cada 20 s mientras hay broker: `{"latido":1}`. Si en 60 s no llega una orden válida
  ni un latido, el Arduino apaga el LED (modo seguro).
- Arduino → PC, estado del LED al arrancar, cuando cambia y en respuesta a cada latido:
  `{"led":"encendido","id":"eq07-20261201T1016","restante_s":120}`. En modo seguro, `"id":"modo_seguro"`.
- Arduino → PC, telemetría del Arduino B cada 2 s: `{"temp_C":23.4,"hum_pct":51.8}`.

## Exportación del dataset a Hugging Face (`export_dataset.py`)

La máquina líder sube cada 10 minutos un CSV con las lecturas nuevas a un repositorio de tipo *dataset* en Hugging Face (`lecturas/AAAA/MM/DD/lecturas_<inicio>_<fin>.csv`), con las mismas columnas que el dataset histórico. El estado (`estado_exportacion.json`) solo avanza después de una subida exitosa. SQLite usa el ID de inserción como cursor y exporta las muestras físicas de n1, incluidas las que llegan atrasadas tras recuperarse MQTT. Si una subida falla, esas lecturas se reintentan en el ciclo siguiente.

Interfaces disponibles:

- **Fuente de lecturas**: `FuenteSQLite` usa `backend.BaseDatos.lecturas_desde(ts)`, mientras `FuenteCSV` permanece disponible para pruebas locales.
- **Liderazgo**: conectado a `puente.lider.crear_verificador_lider()` (lee `puente/datos/estado_lider.json`, con fallback `PUENTE_ES_LIDER=1` si `puente.lider` no está corriendo).

```bash
# Prueba local, sin publicar nada:
python -m puente.export_dataset --fuente-csv lecturas.csv --destino-local salida_export --una-vez --forzar-lider
# Hugging Face cada 10 min (requiere HF_TOKEN con permiso de escritura y HF_DATASET_REPO):
python -m puente.export_dataset --db --intervalo 600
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
