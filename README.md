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

## Instalación y arranque

Desde la raíz del repositorio:

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt -r puente/requirements.txt -r agente/requirements.txt
```

Para ejecutar con Arduino, prepara `.env` a partir de `.env.example`. Configura la CA y las credenciales de Mosquitto por rol, un `API_TOKEN` y la ruta USB estable en `SERIAL_PORT_N1`. El backend escucha en `BACKEND_HOST` y `BACKEND_PORT`, por defecto desde la red local en el puerto 8000.

```bash
.venv/bin/python -m backend
```

El dashboard está en <http://localhost:8000/> y la API en <http://localhost:8000/docs>. El control manual usa el token privado de esa instalación. El [despliegue en dos máquinas](docs/despliegue_cluster.md) incluye Mosquitto, bridge TLS, servicios al inicio y conexión del USB. Los [tópicos MQTT y permisos](broker/topicos.md) explican las responsabilidades de cada usuario.

### Simulación local

Con `mosquitto`, `mosquitto_passwd`, `openssl`, `socat` y `flock` instalados:

```bash
puente/servicios/simular_pc.sh
```

Arranca dos Arduino virtuales, un broker TLS local, SQLite, dashboard y agente. La web identifica las lecturas y el LED como simulados. Los datos y el token de la simulación se guardan en `.cache/eq07-simulacion/`. Puedes cambiar la temperatura de n1 con `EQ07_TEMP_N1_SIM` y el puerto web con `EQ07_PUERTO_WEB_SIM`.

## Pruebas y entrega

```bash
.venv/bin/python -m pytest -q
broker/probar_cluster_local.sh
```

- [Ficha](docs/ficha.md), [arquitectura](docs/arquitectura.md) y [checklist de la rúbrica](docs/checklist.md).
- GitHub Actions ejecuta las pruebas de la API. Los workflows de [entrenamiento](modelo/README.md) y [agente](agente/README.md) describen sus variables y secretos. La exportación usa `HF_DATASET_REPO` y `HF_TOKEN`. El agente usa `DRIVE_ENDPOINT_URL` y `DRIVE_API_KEY`, con ejecución local y caché cuando falla Drive.
- Herramientas de IA declaradas en esta integración: OpenAI Codex para revisión del código, implementación, pruebas y documentación. El agente IoT ejecuta reglas deterministas.
