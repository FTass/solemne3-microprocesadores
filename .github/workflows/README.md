# Workflows

- `backend.yml` ejecuta las pruebas automáticas de la API y MQTT del backend en pushes y pull requests.
- `entrenamiento.yml` entrena y compara contra persistencia. El modelo aprobado conserva un historial de versiones. Configurar `HF_DATASET_REPO` y, para publicar al Hub, `HF_MODEL_REPO` y `HF_TOKEN`.
- `agente.yml` permite ejecutar manualmente el ciclo por reglas. Configurar `EQUIPO_ID=eq07`, el dataset y el endpoint de Apps Script mediante variables y secretos de GitHub.
