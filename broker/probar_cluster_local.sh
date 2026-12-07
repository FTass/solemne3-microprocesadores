#!/usr/bin/env bash
# Prueba de integración local del clúster (2 Mosquitto con bridge TLS + 2 monitores de liderazgo).
# Reproduce la Prueba de Caos 2 en un solo computador y mide el tiempo real de failover (< 30 s)
# más la reincorporación sin split-brain.
#
# No modifica tu .env ni broker/passwd: trabaja de forma aislada en broker/pruebas_local/ (ignorado por git).
#
# Requisitos: mosquitto, mosquitto_passwd, openssl y .venv/bin/python (o python3 con paho-mqtt).
# Uso: broker/probar_cluster_local.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
TRABAJO="$REPO/broker/pruebas_local"
PYTHON="$REPO/.venv/bin/python"
[ -x "$PYTHON" ] || PYTHON="python3"

for cmd in mosquitto mosquitto_passwd openssl "$PYTHON"; do
    command -v "$cmd" >/dev/null 2>&1 || {
        echo "Falta '$cmd'. En Arch/Omarchy instala Mosquitto con: sudo pacman -S mosquitto" >&2
        exit 1
    }
done

rm -rf "$TRABAJO"
mkdir -p "$TRABAJO/certs" "$TRABAJO/data_raspi" "$TRABAJO/data_pc" "$TRABAJO/logs"
umask 077

# 1) Credenciales temporales aleatorias solo para esta prueba
PASS_LIDER="$(openssl rand -hex 12)"
PASS_BRIDGE="$(openssl rand -hex 12)"
PASS_NODO="$(openssl rand -hex 12)"
cat > "$TRABAJO/test.env" <<EOF
EQUIPO_ID=eq07
MQTT_PASS_NODO_N1=${PASS_NODO}
MQTT_PASS_NODO_N2=${PASS_NODO}
MQTT_PASS_BACKEND=${PASS_NODO}
MQTT_PASS_AGENTE=${PASS_NODO}
MQTT_PASS_LIDER=${PASS_LIDER}
MQTT_PASS_BRIDGE=${PASS_BRIDGE}
EOF

cat > "$TRABAJO/passwd" <<EOF
nodo_n1:${PASS_NODO}
nodo_n2:${PASS_NODO}
backend:${PASS_NODO}
agente:${PASS_NODO}
lider:${PASS_LIDER}
bridge:${PASS_BRIDGE}
EOF
mosquitto_passwd -U "$TRABAJO/passwd"
cp "$REPO/broker/acl" "$TRABAJO/acl"
chmod 600 "$TRABAJO/passwd" "$TRABAJO/acl"

# 2) CA y certificado TLS temporal válido para localhost y 127.0.0.1
openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 2 -quiet \
    -keyout "$TRABAJO/certs/ca.key" -out "$TRABAJO/certs/ca.crt" -subj "/CN=eq07-test-ca" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign"
cat > "$TRABAJO/certs/ext.cnf" <<'EOF'
basicConstraints=CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:localhost,IP:127.0.0.1
EOF
openssl req -new -newkey rsa:2048 -nodes -quiet \
    -keyout "$TRABAJO/certs/servidor.key" -out "$TRABAJO/certs/servidor.csr" -subj "/CN=localhost"
openssl x509 -req -in "$TRABAJO/certs/servidor.csr" \
    -CA "$TRABAJO/certs/ca.crt" -CAkey "$TRABAJO/certs/ca.key" -CAcreateserial \
    -sha256 -days 2 -extfile "$TRABAJO/certs/ext.cnf" -out "$TRABAJO/certs/servidor.crt" 2>/dev/null
chmod 600 "$TRABAJO/certs/servidor.key" "$TRABAJO/certs/ca.key"
chmod 644 "$TRABAJO/certs/ca.crt" "$TRABAJO/certs/servidor.crt"

# 3) Configuración de Broker A (simula Raspberry) y Broker B (simula PC con bridge -> A)
PUERTO_RASPI_TLS=18883
PUERTO_PC_TLS=18884

cat > "$TRABAJO/broker_raspi.conf" <<EOF
listener ${PUERTO_RASPI_TLS} 127.0.0.1
allow_anonymous false
password_file ${TRABAJO}/passwd
acl_file ${TRABAJO}/acl
persistence true
persistence_location ${TRABAJO}/data_raspi/
cafile ${TRABAJO}/certs/ca.crt
certfile ${TRABAJO}/certs/servidor.crt
keyfile ${TRABAJO}/certs/servidor.key
EOF

"$REPO/broker/configurar_bridge.sh" \
    --env "$TRABAJO/test.env" \
    --host 127.0.0.1 \
    --puerto "$PUERTO_RASPI_TLS" \
    --ca "$TRABAJO/certs/ca.crt" \
    --maquina pc \
    --salida "$TRABAJO/bridge_pc.conf" >/dev/null

cat > "$TRABAJO/broker_pc.conf" <<EOF
listener ${PUERTO_PC_TLS} 127.0.0.1
allow_anonymous false
password_file ${TRABAJO}/passwd
acl_file ${TRABAJO}/acl
persistence true
persistence_location ${TRABAJO}/data_pc/
cafile ${TRABAJO}/certs/ca.crt
certfile ${TRABAJO}/certs/servidor.crt
keyfile ${TRABAJO}/certs/servidor.key
EOF
printf '\n' >> "$TRABAJO/broker_pc.conf"
cat "$TRABAJO/bridge_pc.conf" >> "$TRABAJO/broker_pc.conf"
chmod 600 "$TRABAJO/broker_raspi.conf" "$TRABAJO/broker_pc.conf" "$TRABAJO/bridge_pc.conf"

PID_BROKER_RASPI=""
PID_BROKER_PC=""
PID_LIDER_RASPI=""
PID_LIDER_PC=""

limpiar() {
    for pid in "$PID_LIDER_RASPI" "$PID_LIDER_PC" "$PID_BROKER_RASPI" "$PID_BROKER_PC"; do
        [ -n "$pid" ] && kill -TERM "$pid" 2>/dev/null || true
    done
    sleep 0.5
    for pid in "$PID_LIDER_RASPI" "$PID_LIDER_PC" "$PID_BROKER_RASPI" "$PID_BROKER_PC"; do
        [ -n "$pid" ] && kill -KILL "$pid" 2>/dev/null || true
    done
}
trap limpiar EXIT INT TERM

leer_campo() {
    "$PYTHON" - "$1" "$2" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
if not p.exists():
    print("")
    sys.exit(0)
try:
    d = json.loads(p.read_text(encoding="utf-8"))
    val = d.get(sys.argv[2], "")
    print("" if val is None else val)
except Exception:
    print("")
PY
}

esperar_campo() {
    local archivo="$1" campo="$2" esperado="$3" limite_s="$4"
    local inicio
    inicio="$(date +%s)"
    while true; do
        local actual
        actual="$(leer_campo "$archivo" "$campo")"
        if [ "$actual" = "$esperado" ]; then
            return 0
        fi
        if [ $(( $(date +%s) - inicio )) -ge "$limite_s" ]; then
            echo "ERROR: timeout (${limite_s}s) esperando ${campo}=${esperado} en ${archivo} (actual='${actual}')" >&2
            return 1
        fi
        sleep 0.5
    done
}

ESTADO_RASPI="$TRABAJO/estado_raspi.json"
ESTADO_PC="$TRABAJO/estado_pc.json"

echo "[1/4] Levantando Broker A (raspi:${PUERTO_RASPI_TLS}) y Broker B (pc:${PUERTO_PC_TLS} con bridge TLS)..."
mosquitto -c "$TRABAJO/broker_raspi.conf" >"$TRABAJO/logs/broker_raspi.log" 2>&1 &
PID_BROKER_RASPI=$!
sleep 1
mosquitto -c "$TRABAJO/broker_pc.conf" >"$TRABAJO/logs/broker_pc.log" 2>&1 &
PID_BROKER_PC=$!
sleep 2

echo "[2/4] Iniciando monitores de liderazgo (raspi y pc)..."
cd "$REPO"
"$PYTHON" -m puente.lider --maquina raspi --broker "127.0.0.1:${PUERTO_RASPI_TLS}" \
    --ca "$TRABAJO/certs/ca.crt" --env "$TRABAJO/test.env" --estado "$ESTADO_RASPI" \
    >"$TRABAJO/logs/lider_raspi.log" 2>&1 &
PID_LIDER_RASPI=$!

"$PYTHON" -m puente.lider --maquina pc --broker "127.0.0.1:${PUERTO_PC_TLS}" \
    --ca "$TRABAJO/certs/ca.crt" --env "$TRABAJO/test.env" --estado "$ESTADO_PC" \
    >"$TRABAJO/logs/lider_pc.log" 2>&1 &
PID_LIDER_PC=$!

esperar_campo "$ESTADO_RASPI" "rol" "lider" 20
esperar_campo "$ESTADO_PC" "rol" "respaldo" 20
esperar_campo "$ESTADO_PC" "lider_actual" "raspi" 20
echo "  OK: raspi es LIDER y pc es RESPALDO (bridge sincronizando latidos)."

echo "[3/4] Prueba de Caos 2: matando abruptamente máquina líder (broker + proceso raspi)..."
T_CAIDA="$("$PYTHON" -c 'import time; print(f"{time.monotonic():.3f}")')"
kill -KILL "$PID_LIDER_RASPI" "$PID_BROKER_RASPI" 2>/dev/null || true
wait "$PID_LIDER_RASPI" "$PID_BROKER_RASPI" 2>/dev/null || true
PID_LIDER_RASPI=""
PID_BROKER_RASPI=""

esperar_campo "$ESTADO_PC" "rol" "lider" 30
T_RECUP="$("$PYTHON" -c 'import time; print(f"{time.monotonic():.3f}")')"
ELAPSED="$("$PYTHON" -c "print(f'{float(${T_RECUP}) - float(${T_CAIDA}):.2f}')")"
echo "  OK: pc asumió como LIDER automáticamente en ${ELAPSED} s (objetivo rúbrica: < 30 s)."

echo "[4/4] Reincorporación: volviendo a levantar broker y monitor raspi..."
mosquitto -c "$TRABAJO/broker_raspi.conf" >"$TRABAJO/logs/broker_raspi_reinc.log" 2>&1 &
PID_BROKER_RASPI=$!
# Damos margen a restart_timeout (5 s) para que el bridge reconecte antes de que raspi arranque
sleep 6
"$PYTHON" -m puente.lider --maquina raspi --broker "127.0.0.1:${PUERTO_RASPI_TLS}" \
    --ca "$TRABAJO/certs/ca.crt" --env "$TRABAJO/test.env" --estado "$ESTADO_RASPI" \
    >"$TRABAJO/logs/lider_raspi_reinc.log" 2>&1 &
PID_LIDER_RASPI=$!

esperar_campo "$ESTADO_RASPI" "rol" "respaldo" 25
esperar_campo "$ESTADO_RASPI" "lider_actual" "pc" 25
ROL_PC="$(leer_campo "$ESTADO_PC" "rol")"
if [ "$ROL_PC" != "lider" ]; then
    echo "ERROR: pc dejó de ser líder durante la reincorporación (rol=${ROL_PC})" >&2
    exit 1
fi
echo "  OK: raspi se reincorporó como RESPALDO sin split-brain (único líder activo: pc)."
echo ""
echo "PRUEBA DE CLUSTER LOCAL EXITOSA (failover medido: ${ELAPSED} s)."
