#!/usr/bin/env bash
# Arranca los procesos del PC (lider + puente o simulador) sin usar systemd.
# Útil en desarrollo, macOS o entornos donde el PC no corre servicios systemd.
#
# Uso:
#   puente/servicios/iniciar_pc_local.sh                  # lider (pc) + puente serie n2
#   puente/servicios/iniciar_pc_local.sh --simulado       # lider (pc) + simulador n2
#   puente/servicios/iniciar_pc_local.sh --maquina raspi --nodo n1
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
PYTHON="${REPO}/.venv/bin/python"
[ -x "$PYTHON" ] || PYTHON="python3"

MAQUINA="pc"
NODO="n2"
SIMULADO="false"
BROKER_ARG=()

while [ $# -gt 0 ]; do
    case "$1" in
        --maquina) MAQUINA="$2"; shift 2 ;;
        --nodo) NODO="$2"; shift 2 ;;
        --simulado) SIMULADO="true"; shift ;;
        --broker) BROKER_ARG=(--broker "$2"); shift 2 ;;
        -h|--help)
            sed -n '2,8p' "$0"
            exit 0
            ;;
        *)
            echo "Opción desconocida: $1" >&2
            exit 2
            ;;
    esac
done

cd "$REPO"
PIDS=()

limpiar() {
    echo ""
    echo "Deteniendo procesos locales..."
    for pid in "${PIDS[@]}"; do
        kill -TERM "$pid" 2>/dev/null || true
    done
    wait 2>/dev/null || true
}
trap limpiar EXIT INT TERM

echo "Iniciando monitor de liderazgo (maquina=${MAQUINA})..."
"$PYTHON" -m puente.lider --maquina "$MAQUINA" "${BROKER_ARG[@]}" &
PIDS+=("$!")

if [ "$SIMULADO" = "true" ]; then
    echo "Iniciando simulador para nodo=${NODO}..."
    "$PYTHON" -m puente.simulador --nodos "$NODO" "${BROKER_ARG[@]}" &
    PIDS+=("$!")
else
    echo "Iniciando puente serie para nodo=${NODO}..."
    "$PYTHON" -m puente.soleme_captura --nodo "$NODO" "${BROKER_ARG[@]}" &
    PIDS+=("$!")
fi

wait
