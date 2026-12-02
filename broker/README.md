# Broker

Mosquitto del equipo 07: sin anónimos, un usuario por rol con ACL (`acl`) y persistencia (`mosquitto.conf`).
Los tópicos y el formato de los mensajes están en `topicos.md`.

```bash
broker/crear_usuarios.sh       # genera broker/passwd desde el .env (variables MQTT_PASS_*)
broker/levantar_broker.sh -v   # levanta el broker con la configuración de esta carpeta
```

Pendiente: bridge entre brokers.
