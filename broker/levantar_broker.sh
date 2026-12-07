#!/usr/bin/env bash
# Levanta el broker de desarrollo con la configuración del repo, sin sudo.
# Uso:
#   broker/levantar_broker.sh [-v]                 # broker solo (ej. Raspberry Pi)
#   broker/levantar_broker.sh --con-bridge [-v]    # broker + bridge.conf (ej. PC de respaldo)
set -euo pipefail

cd "$(dirname "$0")"   # las rutas de mosquitto.conf son relativas a broker/

CON_BRIDGE="false"
ARGS=()
for arg in "$@"; do
    if [ "$arg" = "--con-bridge" ]; then
        CON_BRIDGE="true"
    else
        ARGS+=("$arg")
    fi
done

[ -f passwd ] || { echo "Falta broker/passwd: corre primero broker/crear_usuarios.sh" >&2; exit 1; }
[ -f certs/servidor.crt ] || { echo "Faltan los certificados TLS: corre primero broker/crear_certificados.sh" >&2; exit 1; }
chmod 600 acl passwd certs/*.key   # mosquitto avisa (y en versiones futuras se niega) si son legibles por todos

CONF="mosquitto.conf"
if [ "$CON_BRIDGE" = "true" ]; then
    [ -f bridge.conf ] || { echo "Falta broker/bridge.conf: corre primero broker/configurar_bridge.sh" >&2; exit 1; }
    chmod 600 bridge.conf
    umask 077
    CONF="mosquitto_con_bridge.conf"
    cat mosquitto.conf > "$CONF"
    printf '\n' >> "$CONF"
    cat bridge.conf >> "$CONF"
    chmod 600 "$CONF"
fi

exec mosquitto -c "$CONF" "${ARGS[@]}"
