#!/usr/bin/env bash
# Genera broker/bridge.conf desde broker/bridge.conf.template y el .env.
# El archivo generado contiene remote_password y está excluido en .gitignore.
#
# Uso:
#   broker/configurar_bridge.sh [--env RUTA] [--salida RUTA] [--host HOST] [--puerto PUERTO]
#                               [--ca RUTA_CA] [--sin-tls] [--maquina ID]
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
PLANTILLA="$DIR/bridge.conf.template"
ENV_FILE="$DIR/../.env"
SALIDA="$DIR/bridge.conf"
CA_PATH="certs/ca.crt"
USAR_TLS="true"
HOST_OVERRIDE=""
PUERTO_OVERRIDE=""
MAQUINA_OVERRIDE=""

while [ $# -gt 0 ]; do
    case "$1" in
        --env) ENV_FILE="$2"; shift 2 ;;
        --salida) SALIDA="$2"; shift 2 ;;
        --ca) CA_PATH="$2"; shift 2 ;;
        --host) HOST_OVERRIDE="$2"; shift 2 ;;
        --puerto) PUERTO_OVERRIDE="$2"; shift 2 ;;
        --maquina) MAQUINA_OVERRIDE="$2"; shift 2 ;;
        --sin-tls) USAR_TLS="false"; shift ;;
        -h|--help)
            sed -n '2,7p' "$0"
            exit 0
            ;;
        *)
            echo "Opción desconocida: $1" >&2
            exit 2
            ;;
    esac
done

leer_env() {
    local var="$1"
    local defecto="${2:-}"
    if [ -n "${!var:-}" ]; then
        printf '%s' "${!var}"
        return
    fi
    if [ -f "$ENV_FILE" ]; then
        local val
        val="$(grep -E "^${var}=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' || true)"
        if [ -n "$val" ]; then
            printf '%s' "$val"
            return
        fi
    fi
    printf '%s' "$defecto"
}

[ -f "$PLANTILLA" ] || { echo "No existe la plantilla $PLANTILLA" >&2; exit 1; }
[ -f "$ENV_FILE" ] || { echo "No existe $ENV_FILE" >&2; exit 1; }

EQUIPO_ID="$(leer_env EQUIPO_ID eq07)"
if [[ "${EQUIPO_ID^^}" == *"XX"* ]]; then
    EQUIPO_ID="eq07"
fi

REMOTE_HOST="${HOST_OVERRIDE:-$(leer_env BRIDGE_REMOTE_HOST)}"
PASS_BRIDGE="$(leer_env MQTT_PASS_BRIDGE)"
MAQUINA_ID="${MAQUINA_OVERRIDE:-$(leer_env CLUSTER_MAQUINA_ID pc)}"

if [ "$USAR_TLS" = "true" ]; then
    REMOTE_PORT="${PUERTO_OVERRIDE:-$(leer_env BRIDGE_REMOTE_PORT 8883)}"
    TLS_BLOCK="bridge_cafile ${CA_PATH}
bridge_insecure false"
else
    REMOTE_PORT="${PUERTO_OVERRIDE:-$(leer_env BRIDGE_REMOTE_PORT 1883)}"
    TLS_BLOCK="# TLS desactivado explícitamente (--sin-tls)"
fi

[ -n "$REMOTE_HOST" ] || { echo "Falta BRIDGE_REMOTE_HOST en $ENV_FILE (o pasar --host)" >&2; exit 1; }
[ -n "$PASS_BRIDGE" ] || { echo "Falta MQTT_PASS_BRIDGE en $ENV_FILE" >&2; exit 1; }

umask 077
mkdir -p "$(dirname "$SALIDA")"
TMP="${SALIDA}.tmp"

PASS_BRIDGE="$PASS_BRIDGE" python3 - "$PLANTILLA" "$TMP" "$EQUIPO_ID" "$REMOTE_HOST" "$REMOTE_PORT" "$MAQUINA_ID" "$TLS_BLOCK" <<'PY'
import os
import sys
from pathlib import Path

plantilla, salida, equipo, host, puerto, maquina, tls_block = sys.argv[1:8]
password = os.environ["PASS_BRIDGE"]
contenido = Path(plantilla).read_text(encoding="utf-8")
reemplazos = {
    "__EQUIPO_ID__": equipo,
    "__BRIDGE_REMOTE_HOST__": host,
    "__BRIDGE_REMOTE_PORT__": puerto,
    "__MQTT_PASS_BRIDGE__": password,
    "__CLUSTER_MAQUINA_ID__": maquina,
    "__TLS_BLOCK__": tls_block,
}
for clave, valor in reemplazos.items():
    contenido = contenido.replace(clave, valor)
Path(salida).write_text(contenido, encoding="utf-8")
PY

chmod 600 "$TMP"
mv "$TMP" "$SALIDA"
echo "Listo: $SALIDA -> ${REMOTE_HOST}:${REMOTE_PORT} (equipo=${EQUIPO_ID}, maquina=${MAQUINA_ID}, tls=${USAR_TLS})"
