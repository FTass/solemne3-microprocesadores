#!/usr/bin/env bash
# Demostración aislada: dos nodos virtuales, Mosquitto TLS, SQLite, API y agente.
set -euo pipefail
umask 077

repo="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$repo"
python="$repo/.venv/bin/python"
if [[ ! -x "$python" ]]; then
    echo "Instala primero las dependencias de Python en .venv según el README." >&2
    exit 1
fi
for programa in mosquitto mosquitto_passwd openssl socat flock; do
    command -v "$programa" >/dev/null || { echo "Falta $programa para la simulación." >&2; exit 1; }
done

trabajo="$repo/.cache/eq07-simulacion"
mkdir -p "$trabajo"
exec 9>"$trabajo/ejecucion.lock"
flock -n 9 || { echo "La simulación ya está en ejecución." >&2; exit 1; }

export EQUIPO_ID=eq07 EQ07_SIMULACION=1 EQ07_CONFIRMA_LISTO=1
export MQTT_BROKER_HOST=127.0.0.1 MQTT_BROKER_PORT="${EQ07_PUERTO_MQTT_SIM:-18885}"
export MQTT_CA_CERT="$trabajo/servidor.crt"
export BACKEND_DB="$trabajo/backend.sqlite" BACKEND_MQTT_CLIENT_ID=backend-eq07-simulacion
export CLUSTER_ESTADO_LIDER="$trabajo/lider.json" CLUSTER_PRIORIDAD=100 PUENTE_ES_LIDER=0
export PUENTE_COLA_DIR="$trabajo/colas"
export MQTT_USERNAME= MQTT_PASSWORD=

cd "$trabajo"
if [[ ! -s .env ]]; then
    for rol in NODO_N1 NODO_N2 BACKEND AGENTE LIDER; do
        printf 'MQTT_PASS_%s=%s\n' "$rol" "$(openssl rand -hex 24)"
    done > .env
    printf 'API_TOKEN=%s\n' "$(openssl rand -hex 24)" >> .env
fi
set -a
source .env
set +a

if [[ ! -s servidor.crt || ! -s servidor.key ]]; then
    openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj /CN=127.0.0.1 \
        -addext subjectAltName=IP:127.0.0.1 -keyout servidor.key -out servidor.crt 2>/dev/null
fi
for rol in NODO_N1 NODO_N2 BACKEND AGENTE LIDER; do
    variable="MQTT_PASS_$rol"
    printf '%s:%s\n' "${rol,,}" "${!variable}"
done > passwd.tmp
mosquitto_passwd -U passwd.tmp
mv passwd.tmp passwd
install -m 600 "$repo/broker/acl" acl
cat > mosquitto.conf <<EOF
listener $MQTT_BROKER_PORT 127.0.0.1
allow_anonymous false
password_file passwd
acl_file acl
certfile servidor.crt
keyfile servidor.key
persistence true
EOF

pids=()
limpiar() {
    for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null || true; done
    wait || true
}
trap limpiar EXIT
trap 'exit 0' INT TERM

mosquitto -c mosquitto.conf > broker.log 2>&1 &
pids+=("$!")

cd "$repo"
for nodo in n1 n2; do
    socat "pty,raw,echo=0,link=$trabajo/puente-$nodo" "pty,raw,echo=0,link=$trabajo/arduino-$nodo" &
    pids+=("$!")
    for intento in {1..30}; do
        [[ -e "$trabajo/puente-$nodo" && -e "$trabajo/arduino-$nodo" ]] && break
        sleep .1
    done
    temperatura="${EQ07_TEMP_N1_SIM:-29}"
    [[ "$nodo" == n2 ]] && temperatura=23
    "$python" -m puente.arduino_falso --nodo "$nodo" --puerto "$trabajo/arduino-$nodo" \
        --temperatura "$temperatura" > "$trabajo/arduino-$nodo.log" 2>&1 &
    pids+=("$!")
    "$python" -m puente.soleme_captura --simulado --nodo "$nodo" --puerto "$trabajo/puente-$nodo" \
        > "$trabajo/puente-$nodo.log" 2>&1 &
    pids+=("$!")
done

"$python" -m puente.lider --maquina raspi > "$trabajo/lider.log" 2>&1 &
pids+=("$!")
"$python" -m puente.consumir_decision --desde-sqlite --solo-local --intervalo 10 \
    --cache-dir "$trabajo/agente" --estado "$trabajo/decision.json" > "$trabajo/agente.log" 2>&1 &
pids+=("$!")
"$python" -m uvicorn backend.app:app --host 127.0.0.1 --port "${EQ07_PUERTO_WEB_SIM:-8000}" --timeout-graceful-shutdown 5 \
    > "$trabajo/backend.log" 2>&1 &
pids+=("$!")

echo "Simulación en http://127.0.0.1:${EQ07_PUERTO_WEB_SIM:-8000}/"
echo "Token de control y registros en $trabajo (token en la variable API_TOKEN de .env)"
if wait -n "${pids[@]}"; then
    echo "Un servicio de simulación terminó. Revisa los registros en $trabajo." >&2
    exit 1
else
    exit "$?"
fi
