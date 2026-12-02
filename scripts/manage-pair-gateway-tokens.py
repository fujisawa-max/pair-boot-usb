#!/usr/bin/env python3
"""Extend or revoke one token in an administrator's gateway metadata copy."""
import argparse
from datetime import date, datetime, time, timedelta
import json
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field')
        result[key] = value
    return result


def expiry(spec):
    zone = ZoneInfo('Asia/Tokyo')
    today = datetime.now(zone).date()
    if re.fullmatch(r'\+[1-9][0-9]{0,3}', spec) and int(spec[1:]) <= 3650:
        last_day = today + timedelta(days=int(spec[1:]))
    elif re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', spec):
        last_day = date.fromisoformat(spec)
    else:
        raise ValueError('Use YYYY-MM-DD or +days (1–3650)')
    if last_day < today:
        raise ValueError('Specify today or a future date')
    return int(datetime.combine(last_day + timedelta(days=1), time.min, zone).timestamp())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('extend', 'revoke'))
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--sha256', required=True, help='Token hash from token.json')
    parser.add_argument('--until', help='Final day in Japan time, as YYYY-MM-DD or +days')
    args = parser.parse_args()
    try:
        if (args.until is not None) != (args.action == 'extend'):
            raise ValueError('--until is required only for extend')
        value = json.loads(args.input.read_text(encoding='utf-8'), object_pairs_hook=unique_fields)
        multiple = isinstance(value, dict) and set(value) == {'tokens'}
        entries = value['tokens'] if multiple else [value]
        hashes = set()
        if not isinstance(entries, list) or not entries:
            raise ValueError('Expected nonempty token metadata')
        for entry in entries:
            if (not isinstance(entry, dict) or set(entry) != {'sha256', 'expires_at'}
                    or not isinstance(entry['sha256'], str)
                    or not re.fullmatch(r'[a-f0-9]{64}', entry['sha256'])
                    or entry['sha256'] in hashes
                    or type(entry['expires_at']) is not int
                    or not 1 <= entry['expires_at'] < 2**63):
                raise ValueError('Invalid or duplicate token metadata')
            hashes.add(entry['sha256'])
        selected = next((item for item in entries if item['sha256'] == args.sha256), None)
        if selected is None:
            raise ValueError('Token hash is absent')
        if args.action == 'extend':
            new_expiry = expiry(args.until)
            if new_expiry <= selected['expires_at']:
                raise ValueError('The new deadline must be later than the old one')
            selected['expires_at'] = new_expiry
        else:
            if len(entries) == 1:
                raise ValueError('To revoke the last token, disable the gateway or deploy replacement metadata')
            entries.remove(selected)
        data = json.dumps(value, indent=2) + '\n'
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='ascii') as output:
            output.write(data)
    except (ValueError, OSError, OverflowError, KeyError) as error:
        parser.exit(1, f'Token update stopped: {error}\n')


if __name__ == '__main__':
    main()
