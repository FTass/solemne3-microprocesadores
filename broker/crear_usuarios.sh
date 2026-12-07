#!/usr/bin/env bash
# Genera broker/passwd (contraseñas cifradas de Mosquitto) a partir del .env.
# Es idempotente: cada vez reescribe el archivo completo con los mismos 6 usuarios.
# Uso: broker/crear_usuarios.sh [ruta del .env]   (por defecto, el .env de la raíz del repo)
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="${1:-$DIR/../.env}"
SALIDA="$DIR/passwd"
TMP="$SALIDA.tmp"   # *.tmp está en .gitignore

# usuario:variable del .env que guarda su contraseña
USUARIOS="nodo_n1:MQTT_PASS_NODO_N1 nodo_n2:MQTT_PASS_NODO_N2 backend:MQTT_PASS_BACKEND agente:MQTT_PASS_AGENTE lider:MQTT_PASS_LIDER bridge:MQTT_PASS_BRIDGE"

[ -f "$ENV_FILE" ] || { echo "No existe $ENV_FILE" >&2; exit 1; }

umask 077           # el archivo queda legible solo por su dueño
: > "$TMP"
for par in $USUARIOS; do
    usuario="${par%%:*}"
    variable="${par#*:}"
    # Lee VARIABLE=valor sin ejecutar el .env (no se usa source)
    clave="$(grep -E "^${variable}=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//')"
    if [ -z "$clave" ]; then
        echo "Falta $variable en $ENV_FILE" >&2
        rm -f "$TMP"
        exit 1
    fi
    printf '%s:%s\n' "$usuario" "$clave" >> "$TMP"
done

# Cifra las contraseñas dentro del mismo archivo: nunca pasan por la línea de comandos.
mosquitto_passwd -U "$TMP"
mv "$TMP" "$SALIDA"
echo "Listo: $SALIDA con $(wc -l < "$SALIDA") usuarios."
echo "Si el broker ya estaba corriendo, reinícialo para que lea las claves nuevas."
