# Redes y MQTT (punto 1)

Broker Mosquitto con usuarios y ACL, tópicos del equipo y el puente serie → MQTT de cada nodo,
con cola local, órdenes para el LED y un simulador con los CSV de la Solemne 2.

## Qué hay

| Tarea | Archivos |
|---|---|
| 1. Mosquitto para desarrollo y pruebas | `broker/mosquitto.conf`, `broker/levantar_broker.sh` |
| 2. Usuarios, contraseñas y ACL | `broker/crear_usuarios.sh` (lee el `.env`), `broker/acl` |
| 3. Tópicos de la rúbrica | `broker/topicos.md` |
| 4. QoS 1, persistencia y Last Will | `broker/mosquitto.conf`, `puente/conexion_mqtt.py` |
| 5. `soleme_captura.py` publica por MQTT | `puente/soleme_captura.py`, `puente/lecturas.py`, `puente/config.toml` |
| 6. Cola local si el broker no responde | `puente/cola_local.py` (SQLite) |
| 7. Recepción y validación de órdenes | `puente/ordenes.py` |
| 8. Simulador con los CSV anteriores | `puente/simulador.py` |

`puente/arduino_falso.py` sirve para probar el puente sin hardware, sobre un puerto virtual de `socat`.

## Cómo se levanta

Requisitos en Ubuntu o Raspberry Pi OS: `sudo apt install mosquitto mosquitto-clients python3-venv`.
Para probar sin Arduino también hace falta `socat`.

1. Crear el `.env` en la raíz del repo. No se sube a git, y las dos máquinas usan las mismas claves:

   ```
   EQUIPO_ID=eq07
   MQTT_BROKER_HOST=localhost
   MQTT_BROKER_PORT=1883
   MQTT_PASS_NODO_N1=...
   MQTT_PASS_NODO_N2=...
   MQTT_PASS_BACKEND=...
   MQTT_PASS_AGENTE=...
   MQTT_PASS_LIDER=...
   ```

2. Levantar el broker:

   ```bash
   broker/crear_usuarios.sh          # genera broker/passwd; se puede repetir sin problema
   broker/levantar_broker.sh -v      # -v muestra conexiones y permisos negados
   ```

3. Levantar el puente de cada nodo, desde la raíz del repo:

   ```bash
   python3 -m venv .venv && .venv/bin/pip install -r puente/requirements.txt
   .venv/bin/python -m puente.soleme_captura --nodo n1   # Raspberry, Arduino A
   .venv/bin/python -m puente.soleme_captura --nodo n2   # PC, Arduino B
   ```

   Por defecto toma el primer puerto USB. Con `--puerto` se elige otro (`/dev/ttyUSB0`, `COM3`) y con `--broker` se apunta a otra IP.

4. Simulador, sin Arduino: `.venv/bin/python -m puente.simulador` levanta n1 y n2 a la vez.

### Problemas conocidos en Ubuntu 25.10

Mosquitto trae un perfil de AppArmor que solo le permite leer `/etc/mosquitto`. Para usar la config del repo
hay que agregar una regla local, con sudo y una sola vez:

```bash
sudo sh -c "echo 'owner /RUTA/DEL/REPO/broker/** rwk,' > /etc/apparmor.d/local/mosquitto"
sudo apparmor_parser -r /etc/apparmor.d/mosquitto
```

Si el broker se lanza desde la terminal de VS Code instalado como snap, hay que agregar también la línea
`signal (receive) peer=snap.code.code,`. Sin ella no se lo puede detener desde ahí.
Tampoco puede escribir su salida en un archivo fuera de `broker/`, así que el log se guarda con `| tee`.

## Cómo se probó

El 2 de diciembre de 2026, en el PC de Emilio y sin hardware: broker del repo, Arduino falso en un pty
de `socat` con el formato real del Arduino A, y el puente real (sin simulador).

| Prueba | Resultado |
|---|---|
| Cliente anónimo | `Connection Refused: not authorised` |
| `agente` se suscribe a la telemetría | no recibe nada (8 s, con telemetría pasando cada 2 s) |
| Orden publicada por `nodo_n1` (caos 5, primera parte) | el broker la niega (`Denied PUBLISH`); al nodo no le llega |
| Orden vencida con `agente` (caos 5, segunda parte) | `Orden rechazada (vencida)` en el log del puente |
| Orden repetida (mismo `id`) | `Orden rechazada (repetida)` |
| Orden válida del agente y orden manual del backend | llegan al Arduino; `actuador/led/estado` sale retenido |
| Orden publicada con el puente de n2 caído | el broker la guarda (sesión persistente) y la entrega al volver |
| Desconectar el USB de n1 (caos 1) | `offline (usb_desconectado)` en menos de 2 s; n2 sigue enviando; vuelve a `online` solo, ~5 s después de reconectar |
| El Arduino deja de enviar con el puerto abierto | `offline (sin_datos)` a los ~9 s |
| `kill -9` al puente | el broker publica el Last Will `offline (puente_caido)` en el mismo segundo |
| Detener Mosquitto 20 s (caos 3) | los seq 121 a 132 quedan en cola y llegan al volver; seq 1..136 sin saltos, sin duplicados y en orden |
| Simulador n1 + n2 a la vez | 28 mensajes por nodo, todos con `"simulado": true`, seq sin saltos |

## Para la defensa

- **¿Qué línea de la ACL impide que el agente lea la telemetría?** Ninguna lo prohíbe en forma explícita.
  Mosquitto niega todo lo que no está permitido, y el bloque `user agente` de `broker/acl` solo tiene
  líneas `topic write`. Sin un `topic read` que cubra `nodo/+/telemetria`, el agente no recibe nada.
- **¿Dónde se descarta una orden vencida?** En `puente/ordenes.py`, `ValidadorOrdenes.validar`:
  `if restante <= 0: return None, "vencida"`. El firmware debe volver a revisarla con `ttl_s`.
- **QoS y cortes de red:** ver `broker/topicos.md`.
- **Nodo offline en menos de 30 s:** si se desconecta el USB, el puente lo detecta al leer o tras 10 s sin datos,
  y publica `offline` él mismo, porque sigue conectado al broker. Si el puente muere, el broker publica
  el Last Will: al instante si se cae el proceso, o a los ~22 s (1,5 × keepalive de 15 s) si se corta la red.

## Qué falta según la rúbrica

### Para cerrar el punto 1, con hardware

- **Raspberry:** conectar el Arduino A. Hoy no está conectado y no hay captura corriendo. Después,
  instalar `paho-mqtt` y probar `--nodo n1`. La Raspberry no tiene Mosquitto instalado.
- **PC del equipo:** conectar el Arduino B con su firmware y probar `--nodo n2`.
- **Pruebas 1, 3 y 5 en vivo,** con tiempos medidos y capturas para el informe.
- **Opcional:** TLS en Mosquitto da +2 de bonificación.

### Del resto del equipo

- **Firmware (15):** `firmware/` está vacío. El nodo con LED tiene que aplicar las órdenes con el formato
  serie de `puente/ordenes.py`, reportar el estado del LED, descartar órdenes vencidas (`ttl_s <= 0`) o
  repetidas, usar `millis()` y tener el modo seguro de 60 s. Para el latido que recibe el nodo hay que
  acordar un formato serie: el puente todavía no manda ninguno.
- **Clúster (15):**
  - Bridge de Mosquitto entre la Raspberry y el PC para `micro/eq07/#`. Necesita su propio usuario en `broker/acl`.
  - Elección de líder con el latido en `cluster/lider`. El usuario `lider` ya tiene el permiso.
  - Dejar el broker y los puentes como servicio en las dos máquinas.
  - Pruebas 2 y 4.
- **Backend y frontend (15):** está todo pendiente.
  - API, SQLite y dashboard.
  - Suscribirse con el usuario `backend`.
  - Mandar las órdenes manuales con `"origen": "manual"`.
  - Workflow de pruebas en CI.
- **Datos y modelo (15):** Pancho cerró el ML. La subida real del dataset a Hugging Face sigue sin probarse
  (ver `puente/README.md`).
- **Agente (15):** Tomás cerró el agente, Drive y su workflow.
  - En el líder, `puente/consumir_decision.py` debe correr con `MQTT_USERNAME=agente`.
  - En `politicas.json` y `agente.md` todavía dice `eqXX`.
  - Pruebas 6 y 7.
- **GitHub y entregables:**
  - Agregar a `.env.example` las variables `MQTT_PASS_*` y cambiar `EQUIPO_ID=eq07`.
  - Tercer workflow: pruebas.
  - README raíz con la arquitectura, la instalación, los tópicos (puede enlazar `broker/topicos.md`), las credenciales sin valores y las herramientas de IA usadas, que la pauta exige declarar.
  - `docs/ficha.md`, el diagrama, el informe en PDF y el video.
  - Tag `v1.0`.
