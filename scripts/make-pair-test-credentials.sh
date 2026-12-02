#!/bin/bash
set -euo pipefail
umask 077

usage() {
    echo "使用法: $0 [--existing-ca CA PEM鍵 token.json] [--tokens 件数] [--token-expiry YYYY-MM-DD|+日数] [--certificate-days 日数] 出力先 共通DNS名 ノード名 [ノード名 ...]" >&2
    exit 2
}

token_count=1
token_expiry='+7'
certificate_days=30
passphrase_stdin=false
existing=()
while (( $# )); do
    case $1 in
        --passphrase-stdin)
            passphrase_stdin=true
            shift
            ;;
        --existing-ca)
            (( $# >= 4 && ${#existing[@]} == 0 )) || usage
            existing=("$2" "$3" "$4")
            shift 4
            ;;
        --tokens)
            (( $# >= 2 )) || usage
            token_count=$2
            shift 2
            ;;
        --token-expiry)
            (( $# >= 2 )) || usage
            token_expiry=$2
            shift 2
            ;;
        --certificate-days)
            (( $# >= 2 )) || usage
            certificate_days=$2
            shift 2
            ;;
        --)
            shift
            break
            ;;
        *)
            break
            ;;
    esac
done
if (( $# < 3 )) || [[ ! $token_count =~ ^([1-9][0-9]{0,2}|1000)$ ]]; then
    usage
fi
if [[ ! $certificate_days =~ ^[1-9][0-9]{0,2}$ ]] || (( certificate_days > 364 )); then
    echo 'ノード証明書の日数は1〜364で指定してください（CA証明書は365日有効です）。' >&2
    exit 2
fi

expiry_result=$(python3 - "$token_expiry" <<'PY'
from datetime import datetime, time, timedelta
import re
import sys
from zoneinfo import ZoneInfo

spec = sys.argv[1]
zone = ZoneInfo('Asia/Tokyo')
now = datetime.now(zone)
if re.fullmatch(r'\+[1-9][0-9]{0,3}', spec):
    days = int(spec[1:])
    if days > 3650:
        raise SystemExit('トークン有効日数は1〜3650で指定してください。')
    try:
        valid_through = now.date() + timedelta(days=days)
    except OverflowError as error:
        raise SystemExit('トークン期限の日付が範囲外です。') from error
    expires = datetime.combine(valid_through + timedelta(days=1), time.min, tzinfo=zone)
elif re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', spec):
    try:
        valid_through = datetime.strptime(spec, '%Y-%m-%d').date()
    except ValueError as error:
        raise SystemExit('トークン期限には実在する日付を指定してください。') from error
    if valid_through.isoformat() != spec or valid_through < now.date():
        raise SystemExit('トークン期限には今日以降の日付を指定してください。')
    try:
        expires = datetime.combine(valid_through + timedelta(days=1), time.min, tzinfo=zone)
    except OverflowError as error:
        raise SystemExit('トークン期限の日付が範囲外です。') from error
else:
    raise SystemExit('トークン期限は YYYY-MM-DD または +日数 で指定してください。')

print(f'{int(expires.timestamp())}\t{valid_through.isoformat()}')
PY
)
IFS=$'\t' read -r token_expires_at token_valid_through <<< "$expiry_result"

output=$1
dns_name=$2
shift 2

if [[ ! $dns_name =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$ ]] ||
   (( ${#dns_name} > 253 )); then
    echo '共通DNS名には小文字の完全修飾DNS名を指定してください。' >&2
    exit 2
fi

declare -A seen=()
for node in "$@"; do
    if [[ ! $node =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$ || ${seen[$node]+set} ]]; then
        echo "無効または重複したノード名: $node" >&2
        exit 2
    fi
    seen[$node]=1
done

ca_key=ca-signing.key.pem
if (( ${#existing[@]} )); then
    tool_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
    gateway="$tool_dir/pair-gateway.py"
    [[ -f $gateway ]] || gateway="$tool_dir/../runtime/pair-gateway.py"
    python3 - "$gateway" "${existing[@]}" <<'PYCODE'
import os
from pathlib import Path
import runpy
import stat
import sys

gateway = runpy.run_path(sys.argv[1])
for index, raw in enumerate(sys.argv[2:]):
    path = Path(raw).absolute()
    if path.resolve() != path:
        raise SystemExit('Use ordinary paths without links for existing credentials.')
    file = gateway['read_file'](path.parent, path.name)
    if index == 1 and (not file.startswith(b'-----BEGIN ENCRYPTED PRIVATE KEY-----')
                       or path.stat().st_uid != os.geteuid()
                       or path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
        raise SystemExit('Select an encrypted CA key in restricted storage.')
    if index == 2:
        gateway['credential_metadata'](file)
PYCODE
    ca_key=$(realpath -- "${existing[1]}")
    ca_cert=$(realpath -- "${existing[0]}")
    token_file=$(realpath -- "${existing[2]}")
    openssl x509 -in "$ca_cert" -noout -checkend "$((certificate_days * 86400 + 60))"
fi

mkdir -- "$output"
cd -- "$output"
mkdir -- nodes

# GUI supplies the passphrase over stdin. CLI callers retain OpenSSL prompts.
if "$passphrase_stdin"; then
    IFS= read -r ca_passphrase
    [[ -n $ca_passphrase ]] || usage
fi
ca_openssl() {
    local operation=$1 pass_option=$2
    shift 2
    if "$passphrase_stdin"; then
        openssl "$operation" "$pass_option" stdin "$@" <<< "$ca_passphrase"
    else
        openssl "$operation" "$@"
    fi
}
if (( ${#existing[@]} )); then
    install -m 0600 -- "$ca_cert" ca.pem
    install -m 0600 -- "$token_file" token.json
else
ca_openssl genpkey -pass -algorithm RSA -pkeyopt rsa_keygen_bits:3072 \
    -aes-256-cbc -out ca-signing.key.pem

ca_openssl req -passin -new -x509 -sha256 -days 365 \
    -key ca-signing.key.pem -out ca.pem \
    -subj '/CN=PAIR Lab Test CA' \
    -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
    -addext 'keyUsage=critical,keyCertSign,cRLSign' \
    -addext 'subjectKeyIdentifier=hash'

# 原文は学生への配布用ファイルにだけ保存する。
python3 - "$token_count" "$token_expires_at" <<'PY'
import hashlib
import json
from pathlib import Path
import secrets
import sys

count = int(sys.argv[1])
expires_at = int(sys.argv[2])
if count > 1:
    Path('students').mkdir()

entries = []
for index in range(1, count + 1):
    token = secrets.token_urlsafe(32)
    filename = 'student-token.txt' if count == 1 else f'students/student-{index:03d}.txt'
    with Path(filename).open('x', encoding='ascii') as stream:
        stream.write(token + '\n')
    entries.append({
        'sha256': hashlib.sha256(token.encode('ascii')).hexdigest(),
        'expires_at': expires_at,
    })

metadata = entries[0] if count == 1 else {'tokens': entries}
with Path('token.json').open('x', encoding='ascii') as stream:
    json.dump(metadata, stream, indent=2)
    stream.write('\n')
PY
fi

for node in "$@"; do
    dir="nodes/$node"
    mkdir -- "$dir"

    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 \
        -out "$dir/key.pem"

    openssl req -new -sha256 -key "$dir/key.pem" \
        -out "$node.csr.pem" -subj "/CN=$dns_name"

    serial=$(openssl rand -hex 16)
    ca_openssl x509 -passin -req -sha256 -days "$certificate_days" \
        -in "$node.csr.pem" -CA ca.pem -CAkey "$ca_key" \
        -set_serial "0x$serial" \
        -out "$dir/fullchain.pem" \
        -extfile <(printf '%s\n' \
            'basicConstraints=critical,CA:FALSE' \
            'keyUsage=critical,digitalSignature,keyEncipherment' \
            'extendedKeyUsage=serverAuth' \
            'subjectKeyIdentifier=hash' \
            'authorityKeyIdentifier=keyid:always' \
            "subjectAltName=DNS:$dns_name")

    openssl verify -x509_strict -CAfile ca.pem -no-CApath -no-CAstore -purpose sslserver \
        -verify_hostname "$dns_name" "$dir/fullchain.pem"

    install -m 0600 -- ca.pem "$dir/ca.pem"
    install -m 0600 -- token.json "$dir/token.json"
done

if (( ! ${#existing[@]} )); then
    printf '学生トークン有効期限: %s の終日（Asia/Tokyo）\n' "$token_valid_through"
fi
printf 'ノード証明書有効期間: %s日\n' "$certificate_days"
