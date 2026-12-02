#!/bin/bash
set -euo pipefail
source "$(dirname -- "$0")/paths.sh"
pcr_dir=$(signing_path pcr_directory)
if [[ -z ${PCR_POLICY_DIR:-} && -n ${PAIR_KEYS_ROOT:-} ]]; then
    policy=${PAIR_TPM_POLICY_ID:-pair-boot}
    if [[ $PAIR_KEYS_ROOT != /* || ! $policy =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ || $policy == *. ]]; then
        echo 'Invalid PAIR_KEYS_ROOT or PAIR_TPM_POLICY_ID' >&2
        exit 2
    fi
    policy_dir="$PAIR_KEYS_ROOT/tpm-policy/$policy"
    # Existing signing packets use the RSA-2048 filenames internally.
    signing_aliases=$(mktemp -d)
    trap 'rm -f -- "$signing_aliases/pcr-policy-2048-private.pem" "$signing_aliases/pcr-policy-2048-public.pem"; rmdir -- "$signing_aliases"' EXIT
    ln -s -- "$policy_dir/pcr-policy-private.pem" "$signing_aliases/pcr-policy-2048-private.pem"
    ln -s -- "$policy_dir/pcr-policy-public.pem" "$signing_aliases/pcr-policy-2048-public.pem"
    export PCR_POLICY_DIR="$signing_aliases"
    bash -- "$pcr_dir/sign-pcr-policy.sh"
    exit
fi
exec bash -- "$pcr_dir/sign-pcr-policy.sh"
