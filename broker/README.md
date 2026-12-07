# Broker y bridge Mosquitto

Mosquitto del equipo 07: sin anónimos, un usuario por rol con ACL (`acl`) y persistencia (`mosquitto.conf`).
Escucha en `1883` y en `8883` con TLS; los puentes y el bridge se conectan por `8883`.
Los tópicos y el formato de los mensajes están en `topicos.md`.

## Uso local (desarrollo, sin sudo)

```bash
broker/crear_usuarios.sh       # genera broker/passwd desde .env (incluye usuario bridge)
broker/crear_certificados.sh   # genera la CA y el certificado TLS en broker/certs/ (no se suben)
broker/levantar_broker.sh -v   # levanta el broker base (ej. Raspberry Pi)
```

## Bridge entre Raspberry Pi y PC

El bridge sincroniza bidireccionalmente todo el árbol `micro/eq07/#` (QoS 1, `try_private true`, TLS en `8883`)
y se configura **en un solo lado** (normalmente en el PC apuntando a la IP de la Raspberry Pi) para evitar bucles:

1. Copia `broker/certs/ca.crt` y `broker/certs/ca.key` desde la Raspberry Pi al PC y corre ahí `broker/crear_certificados.sh`.
2. Configura `BRIDGE_REMOTE_HOST=<IP_RASPBERRY>` y `MQTT_PASS_BRIDGE=<clave>` en `.env` (misma clave en ambas máquinas).
3. Genera `broker/bridge.conf` (ignorado por git) y levanta el broker con bridge:

```bash
broker/configurar_bridge.sh
broker/levantar_broker.sh --con-bridge -v
```

## Servicio systemd (Raspberry Pi y PC Linux)

Usa la plantilla `broker/servicios/mosquitto-eq07.conf.template` como base para `/etc/mosquitto/conf.d/eq07.conf`
(contiene las instrucciones de copia y permisos de archivos) y, solo en el PC, genera el bridge con:

```bash
broker/configurar_bridge.sh --ca /etc/mosquitto/certs/ca.crt --salida /tmp/eq07-bridge.conf
sudo mv /tmp/eq07-bridge.conf /etc/mosquitto/conf.d/eq07-bridge.conf
sudo chown mosquitto:mosquitto /etc/mosquitto/conf.d/eq07-bridge.conf
sudo chmod 600 /etc/mosquitto/conf.d/eq07-bridge.conf
sudo systemctl restart mosquitto
```

## Prueba de clúster local (2 brokers + bridge TLS + failover)

Permite probar la Prueba de Caos 2 en un solo computador sin necesidad de Raspberry Pi ni máquinas virtuales:

```bash
broker/probar_cluster_local.sh
```
