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

## Estado del proyecto según la rúbrica (2 de diciembre de 2026)

### Hecho

- **Redes y MQTT (Emilio):** las 8 tareas de este README, probadas sin hardware.
- **Datos y modelo (Pancho):** el modelo predictivo con compuerta contra la persistencia y su workflow de entrenamiento.
- **Agente (Tomás):** el agente por reglas, la carpeta de Google Drive con el Apps Script (probada y funcionando),
  el consumidor del líder (`puente/consumir_decision.py`) y el workflow del agente. Todo está en `main`.

### Lo que le falta a Emilio

- **Arduino B (nodo n2), circuito y firmware:**
  - un Uno con un DHT11 y el LED integrado;
  - firmware en `firmware/nodo2/`, que manda JSON por serie cada 2 s y descarta las lecturas inválidas;
  - aplica las órdenes del LED, descarta las vencidas y las repetidas, y reporta el estado del LED;
  - bucle con `millis()` y modo seguro a los 60 s.
- **Puente:**
  - mandar un latido por serie al nodo con LED, para que el firmware pueda entrar en modo seguro;
  - cambiar `formato` de n2 a `json` en `puente/config.toml`.
- **Con hardware:** probar n1 en la Raspberry, con Pancho, y n2 en el PC. Después, hacer en vivo las pruebas de caos 1, 3 y 5, con tiempos medidos para el informe.
- **Opcional:** TLS en Mosquitto da +2 de bonificación.

### Lo que falta del resto del proyecto

- **Firmware del nodo 1 (Arduino A, en la Raspberry):**
  - Hoy manda CSV, y la pauta pide JSON por serie, un bucle con `millis()` y descartar las lecturas inválidas.
  - El puente acepta los dos formatos (`formato` en `puente/config.toml`).
  - El `.ino` no está en el repo, y hoy el Arduino A no está conectado a la Raspberry.
- **Clúster y redundancia (15):**
  - Bridge entre los dos Mosquitto para `micro/eq07/#`. Necesita su propio usuario en `broker/acl`.
  - Elección de líder con un latido retenido cada 5 s en `cluster/lider`. El usuario `lider` ya tiene permiso.
  - Mosquitto y los puentes como servicio en la Raspberry y en el PC. La Raspberry todavía no tiene Mosquitto.
  - Pruebas 2 y 4, con tiempos medidos.
- **Backend y frontend (15):** está todo pendiente.
  - API con las 6 rutas y SQLite.
  - Suscripción con el usuario `backend`.
  - Órdenes manuales con `"origen": "manual"`.
  - Dashboard con avisos de sistema degradado.
  - Pruebas de 3 rutas en GitHub Actions.
- **Datos y modelo:** falta verificar en vivo la exportación automática a Hugging Face (según `puente/README.md`,
  la subida real no se ha probado) y que el líder descargue y valide `model.json`.
- **Agente:**
  - En el líder, `puente/consumir_decision.py` debe correr con `MQTT_USERNAME=agente`.
  - Cambiar `eqXX` por `eq07` en `politicas.json` y `agente.md`.
  - Pruebas 6 y 7 en la demo.
- **Análisis y defensa (10):**
  - El informe responde las 7 preguntas con datos propios.
  - La 5 (QoS) está resuelta en `broker/topicos.md`.
  - La 6 (cuándo discrepan dos lecturas) aplica directo a nosotros: n1 y n2 miden temperatura y humedad con el mismo DHT11, cuya precisión es ±2 °C y ±5 %RH.
- **GitHub y entregables:**
  - `.env.example` con las variables `MQTT_PASS_*` y `EQUIPO_ID=eq07`.
  - Tercer workflow: pruebas.
  - README raíz con la arquitectura, la instalación, los tópicos, las credenciales sin valores y las herramientas de IA usadas, que la pauta exige declarar.
  - `docs/ficha.md`, el diagrama, el informe en PDF (máximo 6 páginas) y el video (máximo 5 min).
  - Tag `v1.0`.
