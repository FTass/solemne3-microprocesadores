# Solemne 3 de Microprocesadores

Repositorio de preparación para el desarrollo grupal de la Solemne 3. Su objetivo inicial es organizar el trabajo y documentar los componentes pendientes; todavía no implementa firmware, servicios, MQTT, modelos ni agente.

## Estructura

- `.github/workflows/`: futura automatización de pruebas, entrenamiento y agente.
- `firmware/nodo1/`, `firmware/nodo2/`: futuros programas para los Arduino UNO.
- `puente/`: futura comunicación serial, MQTT y servicios externos.
- `broker/`: futura configuración de Mosquitto.
- `backend/`: futura API, persistencia y suscripción MQTT.
- `frontend/`: futura integración del dashboard existente.
- `modelo/`: futura predicción temporal de una variable física.
- `agente/`: futuras decisiones deterministas basadas en reglas.
- `data/`: datasets históricos y ensayos, cuando estén disponibles.
- `docs/`: ficha, arquitectura, informe técnico y evidencias.

## Estado inicial y recursos

El repositorio recibido solo contenía este README. No se encontraron `soleme_captura.py`, datasets históricos ni ensayos de la Solemne 2 para trasladar; tampoco se copiaron archivos de modelo o workflows. Los recursos de la Solemne 2 deben incorporarse desde su repositorio de origen, sin modificarlos ni alterar los datos.

Las carpetas documentan el alcance pendiente. No hay workflows activos ni implementaciones ficticias.

## Restricciones de diseño

- Usar la Raspberry Pi y un PC disponibles; no comprar hardware ni duplicar sensores.
- Considerar dos Arduino UNO solo si se consigue prestado un segundo; el actuador propuesto es el LED integrado.
- Priorizar redundancia de infraestructura, no redundancia sensorial.
- Usar software libre y servicios gratuitos. El agente no usará LLM para decidir.
- Reutilizar el dashboard existente cuando esté disponible y evitar la sobreingeniería.

Las variables de configuración se describen en `.env.example`; no guardar credenciales reales en el repositorio.
