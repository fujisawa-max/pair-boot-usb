#!/bin/bash
# Generate an encrypted PAIR Gateway distribution signing key and its public key.
set -euo pipefail
umask 077
if [[ $# == 0 && -n ${PAIR_KEYS_ROOT:-} ]]; then
    root=${PAIR_KEYS_ROOT}
    cluster=${PAIR_CLUSTER_ID:-}
    dns=${PAIR_GATEWAY_DNS:-}
    if [[ $root != /* || ! -d $root || ! $cluster =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ||
          $cluster == *. || ! $dns =~ ^[a-z0-9][a-z0-9.-]*[a-z0-9]$ ]]; then
        echo 'Set PAIR_KEYS_ROOT, PAIR_CLUSTER_ID and PAIR_GATEWAY_DNS.' >&2
        exit 2
    fi
    set -- "$root/clusters/$cluster/gateways/$dns"
fi
if [[ $# != 1 || ! -t 0 ]]; then
    printf 'Usage: %s NEW_KEY_DIRECTORY (requires an interactive terminal)\n' "$0" >&2
    exit 2
fi
directory=$1
mkdir -- "$directory"
private="$directory/distribution-signing-private.pem"
public="$directory/distribution-signing-public.pem"
if ! openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -aes-256-cbc -out "$private" ||
   ! openssl pkey -in "$private" -pubout -out "$public"; then
    rm -f -- "$private" "$public"
    rmdir -- "$directory"
    exit 1
fi
printf 'Public key for node enrollment: %s\n' "$public"
