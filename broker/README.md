# Broker

Mosquitto del equipo 07: sin anónimos, un usuario por rol con ACL (`acl`) y persistencia (`mosquitto.conf`).
Escucha en 1883 y en 8883 con TLS; los puentes se conectan por 8883.
Los tópicos y el formato de los mensajes están en `topicos.md`.

```bash
broker/crear_usuarios.sh       # genera broker/passwd desde el .env (variables MQTT_PASS_*)
broker/crear_certificados.sh   # genera la CA y el certificado TLS en broker/certs/ (no se suben)
broker/levantar_broker.sh -v   # levanta el broker con la configuración de esta carpeta
```

Un cliente que se conecta por TLS necesita el `ca.crt` del broker. Para que las dos máquinas compartan la CA,
copia `broker/certs/ca.crt` y `ca.key` a la otra máquina antes de correr ahí `crear_certificados.sh`.

Pendiente: bridge entre brokers.
