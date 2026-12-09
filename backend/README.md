# Backend

Backend FastAPI para el sistema IoT del equipo 07.

## Funciones

- Suscripción al árbol `micro/eq07/#` por MQTT con QoS 1.
- Persistencia SQLite de telemetría, estados de nodos, actuadores, decisiones y liderazgo.
- Validación de rangos de sensores y estructuras JSON de MQTT.
- API REST para lecturas y estados.
- Órdenes manuales para `led`, con autenticación Bearer y registro en SQLite.
- Stream SSE para actualizar dashboards en tiempo real.
- Sirve el dashboard estático desde la raíz de la API.
- Exportación de lecturas mediante `BaseDatos.lecturas_desde()`.

## Instalación

```bash
python -m venv .venv
.venv/bin/pip install -r backend/requirements.txt -r puente/requirements.txt
```

Configurar `.env` usando `.env.example`. Como mínimo:

```env
EQUIPO_ID=eq07
MQTT_BROKER_HOST=localhost
MQTT_BROKER_PORT=8883
MQTT_CA_CERT=broker/certs/ca.crt
MQTT_PASS_BACKEND=<clave>
BACKEND_DB=backend/datos/backend.sqlite
API_TOKEN=<token-aleatorio-privado>
```

El token es obligatorio para enviar órdenes manuales. No lo publiques ni lo
incluyas en el código fuente.

Ejecutar:

```bash
.venv/bin/python -m backend
```

El dashboard queda en `http://localhost:8000/`; la documentación interactiva
en `http://localhost:8000/docs`.

## Endpoints principales

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/api/salud` | Estado HTTP y conexión MQTT |
| GET | `/api/lecturas` | Historial con filtros `nodo`, `desde`, `hasta` y `limit` |
| GET | `/api/estado` | Estados de nodos, actuadores y clúster |
| GET | `/api/decisiones` | Historial de decisiones del agente |
| POST | `/api/actuador/{nombre}` | Orden manual autenticada; por ahora, `led` |
| GET | `/api/stream` | Stream SSE de eventos MQTT |

Ejemplo de orden manual:

```bash
curl -X POST http://localhost:8000/api/actuador/led \
  -H 'Authorization: Bearer <API_TOKEN>' \
  -H 'Content-Type: application/json' \
  -d '{"accion":"encender","duracion_s":120,"motivo":"prueba manual"}'
```

Las órdenes manuales tienen duración entre 10 y 300 segundos, vigencia de hasta
300 segundos y prioridad frente al agente durante 10 minutos después de una
publicación MQTT exitosa. El dashboard solicita confirmación y el token antes
de enviar la orden.
