#!/bin/bash
# Shared setup sourced by the three signing commands.
cd -- "${BUILD_DIR:?Set BUILD_DIR to the build folder}"
if [[ ! -f signing-paths.conf ]]; then
    echo 'Missing signing-paths.conf in BUILD_DIR' >&2
    exit 1
fi
signing_path() {
    local name=$1 path
    local -a paths
    mapfile -t paths < <(sed -n "s/^${name}=//p" signing-paths.conf)
    if (( ${#paths[@]} != 1 )); then
        printf 'Expected one setting for %s\n' "$name" >&2
        return 1
    fi
    path=${paths[0]}
    if [[ ! $path =~ ^[A-Za-z0-9._/-]+$ || $path == /* ]]; then
        printf 'Invalid relative path for %s\n' "$name" >&2
        return 1
    fi
    printf '%s\n' "$path"
}
