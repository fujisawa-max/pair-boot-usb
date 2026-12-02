#!/bin/bash
set -euo pipefail
umask 077
if [[ -z ${SIGNING_DIR:-} && -n ${PAIR_KEYS_ROOT:-} ]]; then
    [[ $PAIR_KEYS_ROOT == /* ]] || { echo 'PAIR_KEYS_ROOT must be absolute' >&2; exit 2; }
    SIGNING_DIR="$PAIR_KEYS_ROOT/boot-signing"
fi
key_dir=$(realpath -- "${SIGNING_DIR:?Set SIGNING_DIR to the release signing folder}")
source "$(dirname -- "$0")/paths.sh"
input=$(signing_path cms_input)
output=$(signing_path cms_output)
signer=$(signing_path cms_signer)
[[ ! -e $output && ! -L $output ]] || { echo "Output already exists: $output" >&2; exit 1; }
scratch=$(mktemp -- "$(dirname -- "$output")/.sign-boot-integrity.XXXXXX")
trap 'rm -f -- "$scratch"' EXIT
openssl cms -sign -binary -md sha256 -nocerts -outform DER \
  -signer "$signer" -inkey "$key_dir/gpu-module-signing.key.pem" \
  -in "$input" -out "$scratch"
openssl cms -verify -binary -inform DER -in "$scratch" -content "$input" \
  -certfile "$signer" -nointern -noverify -out /dev/null
ln -T -- "$scratch" "$output"
printf 'Saved %s\n' "$output"
