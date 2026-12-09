# Solemne 3 de Microprocesadores

Sistema IoT distribuido del equipo 07 para monitorear sensores, predecir la
temperatura a 120 segundos y controlar el LED del nodo n1. El agente toma
decisiones deterministas; los nodos y servicios se comunican mediante MQTT.

## Componentes

- `firmware/`: firmware Arduino disponible para el nodo n1.
- `puente/`: comunicación serial, publicación MQTT, liderazgo y consumo de decisiones.
- `broker/`: configuración Mosquitto, usuarios, ACL y certificados TLS.
- `backend/`: API FastAPI, SQLite, suscripción MQTT y dashboard.
- `frontend/`: interfaz estática servida por el backend.
- `agente/` y `modelo/`: decisión por reglas y predicción de temperatura.
- `data/` y `docs/`: datos y documentación del proyecto.

## Ejecutar localmente

1. Crea y configura `.env` a partir de `.env.example`. Define las credenciales
   MQTT y un `API_TOKEN` para proteger el control manual.
2. Instala dependencias e inicia el backend:

   ```bash
   python -m venv .venv
   .venv/bin/pip install -r backend/requirements.txt -r puente/requirements.txt
   .venv/bin/python -m backend
   ```
3. Abre <http://localhost:8000/> para el dashboard y
   <http://localhost:8000/docs> para la API.

Sin broker MQTT, la API y el dashboard pueden abrirse, pero no habrá telemetría
en vivo ni órdenes físicas.

## Pruebas

```bash
.venv/bin/python -m pytest backend/tests -q
```

GitHub Actions ejecuta estas pruebas en `.github/workflows/backend.yml`.
