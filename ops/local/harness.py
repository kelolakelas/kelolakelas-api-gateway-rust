#!/usr/bin/env python3
"""Offline differential artifact ABI. Never starts a candidate or reads credentials.

Transport/capture is owned by the isolated collector. No fields are normalized:
callers must record explicit normalized observations and retain original wire data.
"""
import argparse
import json
import re
import sys
from pathlib import Path

VERSION = 'kel.harness-manifest/v1'
SCENARIOS = {'fresh', 'legacy', 'auth-failure', 'timeout', 'replay', 'state-transition'}
OBSERVABLES = {'status', 'headers', 'body', 'rpc', 'sql', 'redis', 'events', 'sink'}


def require(value, message):
    if not value:
        raise ValueError(message)


def coverage(manifest, records):
    require(manifest.get('version') == VERSION, 'unknown manifest version')
    contracts = manifest.get('contracts')
    require(isinstance(contracts, list) and contracts, 'empty inventory')
    ids = set()
    for contract in contracts:
        sid = contract.get('id')
        require(isinstance(sid, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9./:_-]*', sid), 'invalid stable ID')
        require(sid not in ids, f'{sid}: duplicate stable ID')
        ids.add(sid)
        for field in ('owner', 'evidence', 'version'):
            require(isinstance(contract.get(field), str) and contract[field].strip(), f'{sid}: missing {field}')
    indexed = {}
    for record in records:
        sid = record.get('id')
        require(sid in ids and sid not in indexed, f'{sid}: unknown or duplicate record')
        for field in ('goSha', 'rustSha'):
            require(re.fullmatch(r'[0-9a-f]{40}', record.get(field, '')), f'{sid}: invalid {field}')
        require(record.get('fixture'), f'{sid}: missing fixture')
        require(SCENARIOS <= set(record.get('scenarios', [])), f'{sid}: missing scenarios')
        for field in ('expected', 'actual'):
            require(isinstance(record.get(field), dict) and set(record[field]) == OBSERVABLES,
                    f'{sid}: incomplete {field} observations')
        indexed[sid] = record
    require(ids == set(indexed), 'missing evidence: ' + ','.join(sorted(ids - set(indexed))))
    return indexed


def compare(manifest, records):
    indexed = coverage(manifest, records)
    results = []
    for sid, record in sorted(indexed.items()):
        differences = [key for key in sorted(OBSERVABLES) if record['expected'][key] != record['actual'][key]]
        results.append({**record, 'result': 'FAIL' if differences else 'PASS', 'differences': differences})
    return {'version': 'kel.harness-report/v1', 'results': results,
            'result': 'PASS' if all(r['result'] == 'PASS' for r in results) else 'FAIL'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('records', type=Path)
    args = parser.parse_args()
    try:
        report = compare(json.loads(args.manifest.read_text()), json.loads(args.records.read_text()))
        print(json.dumps(report, sort_keys=True))
        return 0 if report['result'] == 'PASS' else 1
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(json.dumps({'result': 'REJECTED', 'error': str(error)}))
        return 1


if __name__ == '__main__':
    sys.exit(main())
