#!/usr/bin/env bash
# Instala las unidades systemd del equipo 07 en Raspberry Pi o PC Linux.
# Reemplaza __USUARIO__ y __RUTA_REPO__ con los valores de esta máquina.
#
# Uso:
#   puente/servicios/instalar_servicios.sh --rol raspi [--dry-run]
#   puente/servicios/instalar_servicios.sh --rol pc [--dry-run]
set -euo pipefail

DIR_SERVICIOS="$(cd "$(dirname "$0")" && pwd)"
RUTA_REPO="$(cd "$DIR_SERVICIOS/../.." && pwd)"
USUARIO="${SUDO_USER:-$(id -un)}"
ROL=""
DRY_RUN="false"

while [ $# -gt 0 ]; do
    case "$1" in
        --rol) ROL="$2"; shift 2 ;;
        --usuario) USUARIO="$2"; shift 2 ;;
        --dry-run) DRY_RUN="true"; shift ;;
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

case "$ROL" in
    raspi) NODO="n1" ;;
    pc) NODO="n2" ;;
    *)
        echo "Debes indicar --rol raspi o --rol pc" >&2
        exit 2
        ;;
esac

UNIDADES=(
    "eq07-backend.service"
    "eq07-puente@.service"
    "eq07-lider.service"
    "eq07-exportador.service"
    "eq07-consumidor-agente.service"
)

if [ "$DRY_RUN" = "true" ]; then
    echo "[dry-run] Usuario=${USUARIO} Repo=${RUTA_REPO} Rol=${ROL} Nodo=${NODO}"
    for unidad in "${UNIDADES[@]}"; do
        echo "---- /etc/systemd/system/${unidad} ----"
        sed -e "s|__USUARIO__|${USUARIO}|g" -e "s|__RUTA_REPO__|${RUTA_REPO}|g" "$DIR_SERVICIOS/$unidad"
    done
    echo "Comandos que se ejecutarían:"
    echo "  sudo systemctl daemon-reload"
    echo "  sudo systemctl enable --now eq07-backend.service eq07-lider.service eq07-puente@${NODO}.service eq07-exportador.service eq07-consumidor-agente.service"
    exit 0
fi

if [ "$(id -u)" -ne 0 ]; then
    echo "Ejecuta con sudo (o usa --dry-run para previsualizar):" >&2
    echo "  sudo $0 --rol ${ROL}" >&2
    exit 1
fi

for unidad in "${UNIDADES[@]}"; do
    sed -e "s|__USUARIO__|${USUARIO}|g" -e "s|__RUTA_REPO__|${RUTA_REPO}|g" \
        "$DIR_SERVICIOS/$unidad" > "/etc/systemd/system/${unidad}"
    chmod 644 "/etc/systemd/system/${unidad}"
done

systemctl daemon-reload
systemctl enable --now "eq07-backend.service" "eq07-lider.service" "eq07-puente@${NODO}.service" \
    "eq07-exportador.service" "eq07-consumidor-agente.service"

echo "Servicios instalados y activos para rol=${ROL} (nodo=${NODO})."
echo "Verifica estado con:"
echo "  systemctl status eq07-backend eq07-lider eq07-puente@${NODO} eq07-exportador eq07-consumidor-agente"
