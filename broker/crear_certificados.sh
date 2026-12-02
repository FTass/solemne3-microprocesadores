#!/usr/bin/env bash
# Genera los certificados TLS del broker (puerto 8883) en broker/certs/. No se suben al repo.
# La CA se crea una sola vez y se reutiliza. Para que las dos máquinas confíen en la misma CA,
# copia broker/certs/ca.crt y ca.key a la otra máquina antes de correr el script allá.
# El certificado del servidor vale para localhost, el nombre de la máquina y todas sus IP actuales;
# si cambias de red o necesitas otro nombre, vuelve a correrlo y reinicia el broker.
# Uso: broker/crear_certificados.sh [IP o nombre extra ...]
set -euo pipefail

CERTS="$(cd "$(dirname "$0")" && pwd)/certs"
mkdir -p "$CERTS"
cd "$CERTS"
umask 077   # las llaves quedan legibles solo por su dueño

if [ ! -f ca.key ] || [ ! -f ca.crt ]; then
    openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 3650 -quiet \
        -keyout ca.key -out ca.crt -subj "/CN=eq07-ca" \
        -addext "basicConstraints=critical,CA:TRUE" \
        -addext "keyUsage=critical,keyCertSign,cRLSign"
    echo "CA nueva: $CERTS/ca.crt"
else
    echo "Se reutiliza la CA: $CERTS/ca.crt"
fi
chmod 644 ca.crt   # es pública: la necesitan los clientes para verificar al broker

# Nombres e IP para los que vale el certificado del servidor
SAN="DNS:localhost,IP:127.0.0.1,DNS:$(uname -n)"
if command -v ip > /dev/null; then
    for direccion in $(ip -o -4 addr show | awk '{print $4}' | cut -d/ -f1); do
        [ "$direccion" = "127.0.0.1" ] || SAN="$SAN,IP:$direccion"
    done
fi
for extra in "$@"; do
    if [[ "$extra" =~ ^[0-9.]+$ ]]; then SAN="$SAN,IP:$extra"; else SAN="$SAN,DNS:$extra"; fi
done

cat > servidor.ext <<EOF
basicConstraints=CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
subjectAltName=$SAN
EOF
openssl req -new -newkey rsa:2048 -nodes -quiet -keyout servidor.key -out servidor.csr -subj "/CN=$(uname -n)"
openssl x509 -req -in servidor.csr -CA ca.crt -CAkey ca.key -CAcreateserial -sha256 -days 825 \
    -extfile servidor.ext -out servidor.crt
rm -f servidor.csr servidor.ext
echo "Certificado del broker válido para: $SAN"
