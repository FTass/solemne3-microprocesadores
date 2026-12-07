# Tópicos MQTT del equipo 07

| Tópico | Publica | Se suscribe | QoS | Retenido |
|---|---|---|---|---|
| `micro/eq07/nodo/{id}/telemetria` | Puente de cada nodo | Backend | 1 | No |
| `micro/eq07/nodo/{id}/estado` | Puente de cada nodo (Last Will `offline`) | Backend | 1 | Sí |
| `micro/eq07/cluster/lider` | Máquina líder, latido cada 5 s | Máquina de respaldo, backend | 1 | Sí |
| `micro/eq07/actuador/{nombre}/cmd` | Puente del líder (agente) y backend (orden manual) | Nodo con el actuador | 1 | No |
| `micro/eq07/actuador/{nombre}/estado` | Nodo con el actuador | Backend | 1 | Sí |
| `micro/eq07/agente/decision` | Puente del líder | Backend | 1 | No |

Nodos: `n1` es el Arduino A, en la Raspberry, con los sensores y el actuador LED. `n2` es el Arduino B, en el PC, con el DHT11.
El único actuador es `led`, el LED integrado del Arduino A (`n1`).

## Mensajes

Telemetría (`nodo/{id}/telemetria`). El puente agrega `ts` en UTC y `seq`, que es monotónico por nodo y se guarda en disco:

```json
{"nodo": "n1", "seq": 1042, "ts": "2026-12-01T10:15:30Z",
 "lecturas": {"temp_C": 24.6, "hum_pct": 41.0, "luz_lux": 255.8, "dist_cm": 42.6, "bpm": 78, "movimiento": 0}}
```

Las variables llevan la unidad en el nombre: `temp_C` (°C), `hum_pct` (%RH), `luz_lux` (lux), `dist_cm` (cm),
`bpm` (pulsaciones por minuto) y `movimiento` (0/1). Una lectura NaN o fuera del rango de la hoja de datos
del sensor no se publica. `n2` manda solo `temp_C` y `hum_pct`. Lo que sale del simulador trae además `"simulado": true`.

Estado del nodo (`nodo/{id}/estado`, retenido):

```json
{"nodo": "n1", "estado": "online", "ts": "2026-12-01T10:15:30Z"}
{"nodo": "n1", "estado": "offline", "motivo": "usb_desconectado", "ts": "2026-12-01T10:16:02Z"}
{"nodo": "n1", "estado": "offline", "motivo": "puente_caido"}
```

Los motivos de `offline` son:

- `usb_desconectado`: se cayó el puerto serie.
- `sin_datos`: el puerto sigue abierto, pero el Arduino lleva 10 s sin mandar nada.
- `puente_detenido`: el puente se cerró de forma ordenada.
- `puente_caido`: es el Last Will que publica el broker cuando el puente muere. No trae `ts`, porque el mensaje se arma al conectar.

Orden (`actuador/led/cmd`). Toda orden trae `id`, `origen` y `expira`:

```json
{"id": "eq07-20261201T1016", "actuador": "led", "accion": "encender", "duracion_s": 120,
 "origen": "agente", "motivo": "la proyección cruza 27,5 °C", "expira": "2026-12-01T10:21:00Z"}
```

El nodo la valida antes de aplicarla y rechaza la orden si:

- falta un campo;
- el `id` no es un texto corto sin comillas;
- el actuador no es `led`;
- la acción no es `encender` ni `apagar`;
- el origen no es `agente` ni `manual`;
- la duración está fuera de 10 a 300 s;
- ya venció o vence en más de 10 min;
- su `id` ya se había usado.

El motivo de cada rechazo queda en el log del puente.

Estado del actuador (`actuador/led/estado`, retenido). Lo reporta el Arduino y lo reenvía el puente:

```json
{"actuador": "led", "estado": "encendido", "nodo": "n1", "ts": "2026-12-01T10:16:01Z",
 "id": "eq07-20261201T1016", "restante_s": 120}
```

Latido del líder (`cluster/lider`, retenido, QoS 1). Lo publica la máquina líder cada 5 s; si falta durante 15 s, el respaldo incrementa `termino` y asume:

```json
{"lider": "raspi", "prioridad": 100, "termino": 1, "seq": 42, "ts": "2026-12-01T10:16:05Z",
 "degradado": false, "motivos_degradado": [], "nodos": {"n1": "online", "n2": "online"}}
```

Si un líder se detiene de forma ordenada (`SIGTERM`/`SIGINT`), publica una renuncia retenida (`"lider": null, "estado": "renuncia"`) para acelerar el relevo. Si falta algún nodo (`offline` o `sin_reporte`), el campo `"degradado"` pasa a `true` con el detalle en `"motivos_degradado"`.

## Por qué QoS 1

QoS 1 asegura que cada mensaje llegue al menos una vez: el que publica lo reenvía hasta recibir el PUBACK.
Si llega un duplicado, se reconoce sin ambigüedad: la telemetría por el par (`nodo`, `seq`) y las órdenes por su `id`.
QoS 0 perdería mensajes en cada corte de red. QoS 2 cuesta cuatro paquetes por mensaje y no agrega nada, porque los duplicados ya se detectan.

Qué pasa con cada mensaje si se corta la red:

- **Telemetría:** el puente la guarda en su cola SQLite antes de publicarla. Cuando el broker vuelve, la reenvía en orden y sin saltos de `seq`.
- **Órdenes:** el nodo con actuador usa una sesión persistente (`clean_session=False`). El broker le guarda las órdenes QoS 1 mientras está desconectado y se las entrega al volver. Si alguna venció en el intertanto, el nodo la descarta por `expira`.
- **Estados:** son retenidos, así que el backend recibe el último apenas se suscribe. Si el puente muere, el broker publica su Last Will (`offline`) a lo más 1,5 × keepalive (unos 22 s) después.
