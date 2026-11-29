#!/bin/bash
set -euo pipefail
source "$(dirname -- "$0")/paths.sh"
pcr_dir=$(signing_path pcr_directory)
exec bash -- "$pcr_dir/sign-pcr-policy.sh"
