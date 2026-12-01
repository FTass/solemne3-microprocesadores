# Agente Autónomo — Proyecto Microprocesadores (Solemne 3)

> **Pendiente:** Reemplazar `eqXX` por el número oficial del equipo en este archivo, en `politicas.json`, en el nombre de la carpeta de Google Drive (`Agente_eqXX/`) y en las variables de entorno (`EQUIPO_ID`).

## 1. Descripción del proyecto

Sistema IoT distribuido de monitoreo ambiental con arquitectura redundante (Raspberry Pi + PC, dos nodos Arduino y servicios gratuitos en la nube). Los nodos miden variables ambientales (`temp_C`, `hum_pct`, `luz_lux`, `dist_cm`, `movimiento`) y el sistema predice la evolución de la **temperatura (`temp_C`)** para anticipar condiciones de sobretemperatura y accionar el **LED integrado del Arduino (`led`)** como actuador indicador/preventivo.

## 2. Definición de la ficha aplicable al agente

| Campo | Definición |
|---|---|
| **Equipo** | `eqXX` (pendiente confirmar número de equipo) |
| **Variable crítica** | `temp_C` (temperatura en °C) |
| **Horizonte del modelo** | `120 s` (modelo LAD aprobado en `modelo/publicado/model.json`) |
| **Horizonte de proyección** | `300 s` (tendencia lineal reciente + predicción del modelo) |
| **Actuador** | `led` (LED integrado del Arduino) |
| **Estado seguro** | `apagar` (LED apagado si se pierde comunicación o no hay orden válida) |
| **Modo de decisión** | Reglas deterministas, **sin LLM** |

## 3. Reglas de decisión

En cada ciclo, el agente:
1. **Observa** las lecturas recientes y obtiene la predicción a `120 s` mediante el modelo aprobado (`model.json`).
2. **Evalúa su memoria** (`memoria.jsonl`): para decisiones anteriores cuyo horizonte temporal ya venció, contrasta la predicción y la condición de umbral con la temperatura real observada y registra si acertó o falló.
3. **Proyecta la tendencia** reciente de `temp_C` en una ventana de `300 s`.
4. **Decide con reglas deterministas** (parámetros en `politicas.json`):
   - **Encender `led`** si el valor predicho a `120 s` alcanza o supera `umbral_encender_c` (`27.5 °C`), **o** si la tendencia proyectada cruza `umbral_encender_c` dentro de `horizonte_proyeccion_s` (`300 s`) con pendiente positiva significativa (`>= 0.05 °C/min`).
   - **Apagar `led`** si la temperatura actual y la predicha están en o por debajo de `umbral_apagar_c` (`26.5 °C`, histéresis de `1.0 °C`) y la última acción activa conocida fue `encender`.
   - **Mantener (sin acción física)** en cualquier otro caso o cuando el modelo reporta estado degradado (`sin_modelo`, `sin_datos`, `datos_desactualizados`, `sensor_desconectado`, `datos_insuficientes`, `prediccion_invalida`).
5. **Aplica guardarraíles** de `politicas.json` antes de emitir cualquier orden física o alerta.
6. **Publica** `decision.json`, actualiza `memoria.jsonl`, genera un informe con ID determinista en `informes/` y envía alerta (si corresponde).

## 4. Guardarraíles y límites

Los valores activos siempre se leen desde `politicas.json`:
- **Acciones permitidas:** únicamente `encender` y `apagar` sobre `led`.
- **Duración de acción:** entre `10 s` y `300 s` (por defecto `120 s`), con vencimiento (`expira`) de `300 s`.
- **Máximo de acciones por hora:** `4`.
- **Tiempo mínimo entre acciones (cooldown):** `300 s` (5 minutos).
- **Máximo de alertas por hora:** `6`.
- **Prioridad manual:** una orden manual enviada desde el backend/dashboard tiene prioridad durante `600 s` (10 minutos) sobre las decisiones del agente.
- **Límite de autoridad:** el agente **nunca** modifica el firmware ni los umbrales internos de un nodo; solo puede proponer ajustes en los informes y toda orden física es validada nuevamente por la máquina líder y por el nodo antes de ejecutarse.

## 5. Funcionamiento degradado y sin Internet

- Si se pierde la conexión a Internet, el agente opera usando el caché local de `politicas.json`, `memoria.jsonl` y el modelo local `model.json`, almacenando decisiones, memoria e informes en cola local para sincronizarlos automáticamente con Google Drive al restablecerse la red.
