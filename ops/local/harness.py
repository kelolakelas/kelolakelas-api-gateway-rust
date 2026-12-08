#!/usr/bin/env python3
"""Offline differential artifact ABI. Never starts a candidate or reads credentials.

Transport/capture is owned by the isolated collector. No fields are normalized:
callers must record explicit normalized observations and retain original wire data.
"""
import argparse
import copy
import hashlib
import json
import re
import stat
import sys
from pathlib import Path

VERSION = 'kel.harness-manifest/v1'
SCENARIOS = {'fresh', 'legacy', 'auth-failure', 'timeout', 'replay',
             'state-transition', 'va', 'qris', 'card', 'callback-duplicate',
             'callback-late', 'callback-out-of-order', 'provider-timeout',
             'email'}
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
        # Labels alone cannot prove that a scenario was executed. Keep independent
        # captures and their provenance in the report so reviewers can inspect them.
        scenarios = record.get('scenarioEvidence')
        require(isinstance(scenarios, dict) and SCENARIOS <= set(scenarios),
                f'{sid}: missing scenario evidence')
        for name in sorted(SCENARIOS):
            scenario = scenarios[name]
            require(isinstance(scenario, dict), f'{sid}/{name}: invalid scenario evidence')
            for field in ('source', 'fixture'):
                require(isinstance(scenario.get(field), str) and scenario[field].strip(),
                        f'{sid}/{name}: missing {field}')
            captures = []
            for side in ('expected', 'actual'):
                capture = scenario.get(side)
                require(isinstance(capture, dict), f'{sid}/{name}: missing {side} capture')
                require(isinstance(capture.get('captureId'), str) and capture['captureId'],
                        f'{sid}/{name}: missing capture ID')
                require(isinstance(capture.get('observations'), dict)
                        and set(capture['observations']) == OBSERVABLES,
                        f'{sid}/{name}: incomplete {side} capture')
                captures.append(capture)
            require(captures[0]['captureId'] != captures[1]['captureId'],
                    f'{sid}/{name}: independent captures required')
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
        for name, scenario in sorted(record['scenarioEvidence'].items()):
            differences.extend(f'{name}/{key}' for key in sorted(OBSERVABLES)
                               if scenario['expected']['observations'][key]
                               != scenario['actual']['observations'][key])
        results.append({**record, 'result': 'FAIL' if differences else 'PASS', 'differences': differences})
    return {'version': 'kel.harness-report/v1', 'results': results,
            'result': 'PASS' if all(r['result'] == 'PASS' for r in results) else 'FAIL'}


def phase_report(operation, root=Path('/tmp')):
    """Consume sealed captures, never infer parity from live counts or labels.

    The collector exports the receipt only after semantic validation and its own
    comparator controls. Its private journal independently checks every returned
    state against the current plan, preventing stale receipt reuse.
    """
    receipt_path = root / 'collector-measured-state.json'
    def sealed_json(path):
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and not info.st_mode & 0o222, 'unsealed collector evidence')
        return json.loads(path.read_text())

    receipt = sealed_json(receipt_path)
    require(receipt.get('version') == 'kel.collector-state/v1'
            and re.fullmatch(r'[0-9a-f]{64}', receipt.get('planHash', '')),
            'invalid measured receipt')
    states = receipt['states']
    require(set(states) == {'expected', 'actual'}, 'missing measured sides')
    for state in states.values():
        require(set(state) == {'sql', 'redis', 'sink'}
                and all(re.fullmatch(r'[0-9a-f]{64}', value) for value in state.values()),
                'invalid measured state')
    # Locate the unique positive sealed comparator input. Negative-control inputs
    # are also present, but must never be mistaken for the measured golden.
    positives = []
    for directory in sorted(root.glob('measure-*')):
        manifest = sealed_json(directory / 'manifest.json')
        records = sealed_json(directory / 'records.json')
        try:
            report = compare(manifest, records)
        except ValueError:
            continue
        if report['result'] == 'PASS':
            positives.append((manifest, records))
    require(len(positives) == 1, 'unique measured comparator golden required')
    manifest, records = positives[0]
    require(len(records) == 1, 'single measured aggregate required')
    for side in ('expected', 'actual'):
        for key in ('sql', 'redis', 'sink'):
            values = {name: scenario[side]['observations'][key]
                      for name, scenario in records[0]['scenarioEvidence'].items()}
            digest = hashlib.sha256(json.dumps(
                values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            require(digest == states[side][key], 'stale measured state: ' + side + '/' + key)
    checks = {}
    if operation == 'go-vs-go':
        checks = {'equal': states['expected'] == states['actual'],
                  'independent-reset': all(
                      scenario['expected']['captureId'] != scenario['actual']['captureId']
                      for record in records for scenario in record['scenarioEvidence'].values())}
    elif operation == 'corrupt-golden':
        corrupted = copy.deepcopy(records)
        corrupted[0]['actual']['sql'] = {'candidate-corrupt-golden': True}
        report = compare(manifest, corrupted)
        checks = {'corruption-detected': report['result'] == 'FAIL' and any(
            row['id'] == records[0]['id'] and row['result'] == 'FAIL'
            and 'sql' in row['differences'] for row in report['results'])}
    elif operation == 'missing-coverage':
        rejected = []
        for field in ('owner', 'evidence'):
            invalid = copy.deepcopy(manifest)
            del invalid['contracts'][0][field]
            try:
                compare(invalid, records)
            except ValueError as error:
                rejected.append('missing ' + field in str(error))
            else:
                rejected.append(False)
        checks = {'missing-case-detected': all(rejected)}
    elif operation in ('sql', 'redis', 'sink'):
        fields = {'sql': ('rows', 'types', 'transactions'),
                  'redis': ('keys', 'ttl', 'ownership'),
                  'sink': ('payload', 'count', 'no-external-delivery')}[operation]
        # Semantic capture validation is collector-owned; equality is checked
        # again by the candidate comparator above over full observables.
        checks = {field: states['expected'][operation] == states['actual'][operation]
                  for field in fields}
    elif operation == 'acceptance':
        checks = {'acceptance-satisfied': states['expected'] == states['actual']}
    else:
        raise ValueError('unknown phase operation')
    require(checks and all(checks.values()), 'measured phase check failed')
    ids = [operation]
    if operation == 'acceptance':
        inventory = json.loads((Path(__file__).parent / 'pins/harness.json').read_text())
        ids = [entry['id'] for entry in inventory['contracts'] if entry['id'].startswith('AC-')]
        require(len(ids) == 5, 'acceptance inventory incomplete')
    pairs = {cid: {side: {'version': 'kelolakelas.fixture-observation/v1',
                         'case': cid, 'assertions': checks, 'state': states[side],
                         'platform': None}
                   for side in ('expected', 'actual')} for cid in ids}
    negative = operation in ('corrupt-golden', 'missing-coverage')
    return {'result': 'EXPECTED_REJECTION' if negative else 'PASS', 'casePairs': pairs}, int(negative)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--phase':
        try:
            report, code = phase_report(sys.argv[2])
            print(json.dumps(report, sort_keys=True))
            return code
        except (ValueError, KeyError, TypeError, OSError) as error:
            print(json.dumps({'result': 'REJECTED', 'error': str(error)}))
            return 2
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
