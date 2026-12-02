#!/usr/bin/env bash
# Levanta el broker de desarrollo con la configuración del repo, sin sudo.
# Uso: broker/levantar_broker.sh [-v]   (-v muestra cada conexión y cada permiso negado)
set -euo pipefail

cd "$(dirname "$0")"   # las rutas de mosquitto.conf son relativas a broker/
[ -f passwd ] || { echo "Falta broker/passwd: corre primero broker/crear_usuarios.sh" >&2; exit 1; }
[ -f certs/servidor.crt ] || { echo "Faltan los certificados TLS: corre primero broker/crear_certificados.sh" >&2; exit 1; }
chmod 600 acl passwd certs/*.key   # mosquitto avisa (y en versiones futuras se niega) si son legibles por todos
exec mosquitto -c mosquitto.conf "$@"
