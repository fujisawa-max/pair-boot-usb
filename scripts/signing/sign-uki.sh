#!/bin/bash
set -euo pipefail
umask 077
if [[ -z ${SIGNING_DIR:-} && -n ${PAIR_KEYS_ROOT:-} ]]; then
    [[ $PAIR_KEYS_ROOT == /* ]] || { echo 'PAIR_KEYS_ROOT must be absolute' >&2; exit 2; }
    SIGNING_DIR="$PAIR_KEYS_ROOT/boot-signing"
fi
key_dir=$(realpath -- "${SIGNING_DIR:?Set SIGNING_DIR to the Secure Boot signing folder}")
source "$(dirname -- "$0")/paths.sh"
input=$(signing_path uki_input)
output=$(signing_path uki_output)
[[ ! -e $output && ! -L $output ]] || { echo "Output already exists: $output" >&2; exit 1; }
verify_cert=$(signing_path uki_verify_cert)
scratch=$(mktemp -d -- "$(dirname -- "$output")/.sign-uki.XXXXXX")
trap 'rm -f -- "$scratch/signed.efi"; rmdir -- "$scratch"' EXIT
sbsign --key "$key_dir/gpu-module-signing.key.pem" --cert "$key_dir/secure-boot.cert.pem" \
  --output "$scratch/signed.efi" "$input"
sbverify --cert "$verify_cert" "$scratch/signed.efi"
ln -T -- "$scratch/signed.efi" "$output"
printf 'Saved %s\n' "$output"
