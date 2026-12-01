# Agente autónomo (reglas deterministas y Google Drive)

Agente IoT basado exclusivamente en **reglas deterministas (sin LLM)** que observa las lecturas de temperatura (`temp_C`), ejecuta inferencia con el modelo aprobado en `modelo/publicado/model.json`, evalúa sus aciertos y errores pasados en `memoria.jsonl`, proyecta la tendencia reciente y decide accionar el actuador `led` respetando los guardarraíles definidos en `politicas.json`.

> **Pendiente:** Reemplazar `eqXX` por el número oficial de equipo en `EQUIPO_ID`, en `politicas.json`, en `agente.md` y en el nombre de la carpeta de Google Drive (`Agente_eqXX/`).

## Estructura

| Archivo / Carpeta | Función |
|---|---|
| `agente.py` | Punto de entrada CLI del ciclo completo (GitHub Actions o ejecución local) |
| `reglas.py` | Motor de decisión por reglas, proyección de tendencia y validación de guardarraíles |
| `memoria.py` | Gestión de `memoria.jsonl`, evaluación de aciertos/errores y ventanas deslizantes |
| `drive_client.py` | Cliente autenticado de Apps Script + caché local y cola offline (`pendientes_sync.json`) |
| `informes.py` | Generación de informes Markdown con ID determinista y alerta opcional por Telegram |
| `apps_script/Code.gs` | Código del Web App de Google Apps Script con autenticación por `DRIVE_API_KEY` |
| `drive_templates/` | Plantillas iniciales para subir a `Agente_eqXX/` (`agente.md`, `politicas.json`, `memoria.jsonl`) |
| `tests/` | Pruebas automáticas con `pytest` |

## Reglas y guardarraíles

Todos los parámetros viven en `politicas.json` (en Drive o caché local):

- **Encender `led`:** si el valor predicho a `120 s` alcanza `>= 27.5 °C`, o si la tendencia reciente (`pendiente >= 0.05 °C/min`) proyecta cruzar `27.5 °C` dentro de `300 s`.
- **Apagar `led`:** si tanto el valor actual como el predicho bajan a `<= 26.5 °C` (histéresis de `1.0 °C`) y la última acción ejecutada fue `encender`.
- **Estados degradados:** ante `sin_modelo`, `sin_datos`, `datos_desactualizados`, `sensor_desconectado`, `datos_insuficientes` o `prediccion_invalida`, el agente no emite órdenes físicas y deja el actuador bajo control seguro (`apagar`).
- **Guardarraíles:**
  - Acciones permitidas: `["encender", "apagar"]` sobre `led`.
  - Duración permitida: `10 s` – `300 s` (defecto `120 s`), vencimiento (`expira`) a `300 s`.
  - Máximo `4` acciones por hora y cooldown mínimo de `300 s` entre acciones.
  - Máximo `6` alertas por hora.
  - Prioridad de órdenes manuales durante `600 s` (10 min), verificada por el líder en `puente/consumir_decision.py`.
  - El agente nunca modifica firmware ni umbrales de un nodo (`puede_modificar_firmware: false`, `puede_modificar_umbrales_nodo: false`).

## Instalación y ejecución local

```bash
pip install -r agente/requirements.txt

# Ejecutar pruebas automáticas
python -m pytest agente/tests -q

# Ciclo local con datos históricos (sin conectar a Google Drive)
python -m agente.agente --fuente local --datos "data/*.csv" --usar-ultimo-ts --solo-local

# Ciclo conectado a Google Drive (requiere DRIVE_ENDPOINT_URL y DRIVE_API_KEY en el entorno)
python -m agente.agente --fuente local --datos "data/*.csv" --usar-ultimo-ts
```

## Consumo y validación desde la máquina líder

El puente de la máquina líder descarga `decision.json` y `politicas.json`, vuelve a validar esquema, vencimiento, duplicados, guardarraíles y prioridad manual de 10 minutos, y publica en MQTT (`micro/{equipo}/actuador/{actuador}/cmd` y `micro/{equipo}/agente/decision` con QoS 1, no retenido):

```bash
# Prueba local sin Mosquitto (escribe mensajes en puente/publicaciones.jsonl)
python -m puente.consumir_decision --solo-local --publicador-local puente/publicaciones.jsonl --forzar-lider --una-vez

# Simular registro de orden manual (bloquea al agente durante 10 minutos)
python -m puente.consumir_decision --registrar-orden-manual
```

## Modo offline y sincronización (Prueba de caos 4)

Cuando no hay conectividad con Google Apps Script:
1. El agente lee `politicas.json` y `memoria.jsonl` desde `agente/cache_local/`.
2. Guarda `decision.json`, `memoria.jsonl` y el informe en `agente/cache_local/` y registra los cambios en `agente/cache_local/pendientes_sync.json`.
3. El líder puede seguir consumiendo `decision.json` desde esa caché local.
4. En el primer ciclo con Internet disponible, `AlmacenAgente.sincronizar_pendientes()` sube el lote completo a Google Drive de forma idempotente (deduplicando memoria por `id` e informes por nombre determinista).

## Configuración de Google Drive y Apps Script

1. Crear en Google Drive la carpeta `Agente_eqXX/` con subcarpeta `informes/` y subir los archivos de `agente/drive_templates/`. Compartirla con el docente como **Lector**.
2. En [script.google.com](https://script.google.com), pegar `agente/apps_script/Code.gs`.
3. En **Configuración del proyecto -> Propiedades de secuencia de comandos**, definir `DRIVE_API_KEY` (clave aleatoria fuerte) y `DRIVE_FOLDER_ID` (ID de la carpeta `Agente_eqXX/`).
4. Desplegar como **Aplicación web** (*Ejecutar como: Yo*, *Acceso: Cualquier persona*) y guardar la URL en `DRIVE_ENDPOINT_URL` (GitHub Secret y `.env` local).

## Alertas por Telegram (opcional, +2 pts)

Si se definen `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` (en `.env` o GitHub Secrets), cada alerta emitida dentro del límite horario se envía automáticamente por Telegram. Si no están configuradas o falla la red, el agente continúa sin error.
