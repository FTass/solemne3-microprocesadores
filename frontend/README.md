# Frontend

Dashboard web estático para monitorear el equipo 07 y enviar órdenes manuales
al backend FastAPI. No requiere Node.js, npm ni compilación.

## Ejecutar localmente

Configura `API_TOKEN` y las credenciales MQTT en `.env`, luego inicia el backend:

```bash
.venv/bin/python -m backend
```

Abre <http://localhost:8000/>. FastAPI sirve el dashboard y su API desde el
mismo origen; la interfaz escucha `/api/stream` mediante SSE.

Para usar un backend en otra dirección, abre el dashboard con el parámetro `api`:

```text
http://localhost:8080/?api=http://192.168.1.20:8000
```

También se puede definir `window.API_BASE_URL` antes de cargar `app.js`.

## Dashboard

- Muestra las últimas lecturas de temperatura, humedad, luminosidad, distancia, pulso y movimiento por los nodos que exponen esas variables.
- Grafica hasta 50 lecturas recientes de temperatura por nodo.
- Muestra el estado reportado de n1/n2, actuador LED, agente y líder del clúster.
- Permite enviar órdenes manuales al LED con duración, motivo, confirmación y token.
- Señala desconexión del broker, nodos caídos, clúster degradado, modo seguro y agente en modo reglas. Identifica datos históricos y simulados.
- Actualiza datos, decisiones y alertas al recibir eventos por Server-Sent Events.

Los recursos del backend se configuran en `backend/README.md`. La API permite
orígenes CORS para que el servidor estático local pueda conectarse.
