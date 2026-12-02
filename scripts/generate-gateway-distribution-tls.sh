#!/bin/bash
# Generate a private CA and TLS certificate for a PAIR distribution server.
set -euo pipefail
umask 077
if [[ $# == 1 && -n ${PAIR_KEYS_ROOT:-} ]]; then
    root=${PAIR_KEYS_ROOT}
    server=${PAIR_DISTRIBUTION_SERVER_ID:-}
    if [[ $root != /* || ! -d $root || ! $server =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ || $server == *. ]]; then
        echo 'Set PAIR_KEYS_ROOT and PAIR_DISTRIBUTION_SERVER_ID.' >&2
        exit 2
    fi
    set -- "$root/distribution-servers/$server" "$1"
fi
if [[ $# != 2 || ! -t 0 ]]; then
    echo "Usage: $0 NEW_OUTPUT_DIRECTORY TLS_HOSTNAME (interactive terminal)" >&2
    exit 2
fi
output=$1
host=$2
dns_pattern='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$'
if [[ ${#host} -gt 253 || ! $host =~ $dns_pattern ]]; then
    echo 'Enter the TLS hostname without a port or path.' >&2
    exit 2
fi
mkdir -- "$output"
cd -- "$output"
mkdir -- ca server public
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -aes-256-cbc -out ca/ca.key.pem
openssl req -new -x509 -sha256 -days 3650 -key ca/ca.key.pem \
    -subj "/CN=PAIR distribution CA" -out public/distribution-ca.pem \
    -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
    -addext 'keyUsage=critical,keyCertSign,cRLSign' -addext 'subjectKeyIdentifier=hash'
scratch=$(mktemp -d)
trap 'rm -f -- "$scratch/request.pem" "$scratch/extensions.cnf"; rmdir -- "$scratch"' EXIT
openssl req -new -newkey rsa:2048 -noenc -sha256 -subj "/CN=PAIR distribution server" \
    -keyout server/key.pem -out "$scratch/request.pem"
cat > "$scratch/extensions.cnf" <<EXT
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always
subjectAltName=DNS:$host
EXT
openssl x509 -req -sha256 -days 365 -in "$scratch/request.pem" \
    -CA public/distribution-ca.pem -CAkey ca/ca.key.pem \
    -set_serial "0x01$(openssl rand -hex 16)" -extfile "$scratch/extensions.cnf" \
    -out server/fullchain.pem
openssl verify -x509_strict -purpose sslserver -verify_hostname "$host" \
    -CAfile public/distribution-ca.pem server/fullchain.pem
printf '%s\n' 'Docker TLS directory: server/' 'Public CA for PAIR Boot Manager: public/distribution-ca.pem'
