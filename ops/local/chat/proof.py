"""Rebuild KEL-237 contract evidence from independent Go and Rust captures.

Run with the audited C7 work copy on PYTHONPATH. Only normalized fingerprints
and case names leave the sandbox. Raw captures can contain private test data.
"""
import argparse
import json
from pathlib import Path

import kel_chat_integration_contract as contracts
import kel_chat_integration_evidence as integration
import kel_chat_internal_evidence as internal
import kel_chat_internal_proof as internal_proof
import kel_chat_ws_evidence as ws
import kel_chat_ws_proof as ws_proof
import kel_chat_rest_evidence as rest
from kel_chat_http_proof import rest_spec
from kel_execution import digest, require

SEAL = 'cfbfb769e7ae735399c23e66ad8b9e9347d2081f49ce7db34ebbf13712b18d10'
SIDES = ('go', 'rust')


def pair(directory, name, fixture):
    arms = {}
    for side in SIDES:
        path = directory / f'{name}-{fixture}-{side}.json'
        arm = json.loads(path.read_text())
        require(arm['fixture'] == fixture, 'Wrong fixture')
        require(arm['order'] == (None if name == 'rest' else 'race') and arm['egress']['exit'] != 0,
                'Wrong order or reachable egress')
        arms[side] = arm
    require(arms['go']['reset'] == arms['rust']['reset'], 'Different initial database states')
    return arms


def row(fixture, contract, names, expected, actual):
    require(names and expected == actual, f'{fixture}: {contract} mismatch')
    return dict(id=contract, fixture=fixture, cases=names, goSha=contracts.PINS['chat'],
                rustSha=contracts.CHAT_RUST, expected=digest(expected), actual=digest(actual),
                result='PASS', problems=[])


def leaf_rows(fixture, family, arms, oracle):
    if family == 'rest':
        plan = {'oracle': {k: {'original': v} for k, v in contracts.PINS.items()}}
        rows = rest.match(arms['go'], arms['rust'], fixture, rest_spec(plan), contracts.CHAT_RUST)
        require(all(r['result'] == 'PASS' for r in rows), f'{fixture}: REST mismatch')
        return rows
    require(not oracle.compare(arms['go'], arms['rust'], fixture, oracle.load_seal(
        internal_proof.SEAL if family == 'internal' else ws_proof.SEAL,
        internal_proof.SEAL_HASH if family == 'internal' else ws_proof.SEAL_HASH)), f'{fixture}: {family} mismatch')
    projected = {side: oracle.project(arm, fixture, side) for side, arm in arms.items()}
    if family == 'ws':
        covered = ws_proof.exercised(arms['go'])
        require(covered == ws_proof.exercised(arms['rust']), 'WebSocket coverage drift')
        tickets = ws_proof.tickets(arms['go']) + ws_proof.tickets(arms['rust'])
        require(tickets and len(set(tickets)) == len(tickets), 'Repeated ticket in independent arms')
        neutral = ws.neutral_digest
    else:
        covered = {cid: [name for name, cap in arms['go']['cases'].items()
                         if any(r['request']['path'].rstrip('/') == path
                                for step in cap['steps'] for r in step['replies'])]
                   for cid, path in internal.contract.PATHS.items()}
        neutral = lambda name, value: internal.neutral_digest(value)
    rows = []
    for cid, names in covered.items():
        facts = {side: {name: neutral(name, p[name]) for name in names} for side, p in projected.items()}
        rows.append(row(fixture, cid, names, facts['go'], facts['rust']))
    return rows


def integration_rows(fixture, arms):
    seal = integration.load_seal(Path(integration.__file__).with_name('kel_contracts') /
                                 'chat-integration-seal.json', SEAL)
    errors = integration.compare(arms['go'], arms['rust'], fixture, seal)
    require(not errors, f'{fixture}: {errors}')
    projections = {side: integration.project(arm, fixture, side) for side, arm in arms.items()}
    rows = []
    for name in integration.cases.ORDER:
        values = {side: integration.neutral_digest(name, p[name]) for side, p in projections.items()}
        rows.append(row(fixture, contracts.PREFIX + name, [name], values['go'], values['rust']))
    return rows


def verify(fixture, cutover, leaves, inventory):
    for directory in (cutover, leaves):
        teardown = json.loads((directory / 'teardown.json').read_text())
        require(teardown['ownedAbsent'] and teardown['networkAbsent'], 'Sandbox teardown incomplete')
    rows = integration_rows(fixture, pair(cutover, 'capture', fixture))
    for family, oracle in [('rest', rest), ('internal', internal), ('ws', ws)]:
        rows.extend(leaf_rows(fixture, family, pair(leaves, family, fixture), oracle))
    ids = sorted(r['id'] for r in rows)
    owned = sorted(r['id'] for key in ('contracts', 'chatInternalContracts', 'chatIntegrationContracts')
                   for r in inventory[key] if r['owner'] == 'chat-rust')
    audit = contracts.PREFIX + 'coverage-audit'
    require(sorted(ids + [audit]) == owned == sorted(contracts.ALL_IDS), 'Unmapped or duplicated Chat contracts')
    rows.append(row(fixture, audit, ids, owned, sorted(ids + [audit])))
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fresh', nargs=2, type=Path, required=True, metavar=('CUTOVER', 'LEAVES'))
    parser.add_argument('--legacy', nargs=2, type=Path, required=True, metavar=('CUTOVER', 'LEAVES'))
    args = parser.parse_args()
    inventory = json.loads(Path(__file__).resolve().parents[1].joinpath('inventory.json').read_text())
    rows = verify('fresh', *args.fresh, inventory) + verify('legacy', *args.legacy, inventory)
    print(json.dumps(rows, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
