import copy
import json
import unittest
from pathlib import Path

import harness


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads((Path(__file__).parent / 'pins/harness.json').read_text())
        observations = {key: None for key in harness.OBSERVABLES}
        self.records = [dict(id=c['id'], goSha=c['version'], rustSha='a' * 40,
                             fixture='unit-only-not-runtime', scenarios=sorted(harness.SCENARIOS),
                             scenarioEvidence={name: {
                                 'source': 'unit-test-only', 'fixture': 'unit-only-not-runtime',
                                 'expected': {'captureId': name + '-a', 'observations': copy.deepcopy(observations)},
                                 'actual': {'captureId': name + '-b', 'observations': copy.deepcopy(observations)},
                             } for name in harness.SCENARIOS},
                             expected=copy.deepcopy(observations), actual=copy.deepcopy(observations))
                        for c in self.manifest['contracts']]

    def test_equal(self):
        self.assertEqual(harness.compare(self.manifest, self.records)['result'], 'PASS')

    def test_corrupt_golden(self):
        self.records[0]['actual']['body'] = {'corrupt': True}
        report = harness.compare(self.manifest, self.records)
        self.assertEqual(report['result'], 'FAIL')
        failed = [r for r in report['results'] if r['result'] == 'FAIL']
        self.assertEqual(failed[0]['id'], self.records[0]['id'])
        self.assertEqual(failed[0]['differences'], ['body'])

    def test_missing_coverage(self):
        for field in ('owner', 'evidence'):
            manifest = copy.deepcopy(self.manifest)
            manifest['contracts'][0][field] = ''
            with self.assertRaisesRegex(ValueError, field):
                harness.compare(manifest, self.records)
        with self.assertRaisesRegex(ValueError, 'missing evidence'):
            harness.compare(self.manifest, self.records[:-1])

    def test_each_observable_is_compared(self):
        for key in harness.OBSERVABLES:
            records = copy.deepcopy(self.records)
            records[0]['actual'][key] = 'different'
            self.assertEqual(harness.compare(self.manifest, records)['result'], 'FAIL')

    def test_scenario_gaps_and_duplicate_ids_rejected(self):
        for scenario in harness.SCENARIOS:
            records = copy.deepcopy(self.records)
            records[0]['scenarios'].remove(scenario)
            with self.assertRaisesRegex(ValueError, 'missing scenarios'):
                harness.compare(self.manifest, records)
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            harness.compare(self.manifest, self.records + self.records[:1])

    def test_labels_without_measured_scenarios_rejected(self):
        for name in harness.SCENARIOS:
            records = copy.deepcopy(self.records)
            del records[0]['scenarioEvidence'][name]
            with self.assertRaisesRegex(ValueError, 'missing scenario evidence'):
                harness.compare(self.manifest, records)
        del self.records[0]['scenarioEvidence']
        with self.assertRaisesRegex(ValueError, 'missing scenario evidence'):
            harness.compare(self.manifest, self.records)

    def test_same_capture_rejected(self):
        scenario = self.records[0]['scenarioEvidence']['replay']
        scenario['actual']['captureId'] = scenario['expected']['captureId']
        with self.assertRaisesRegex(ValueError, 'independent captures'):
            harness.compare(self.manifest, self.records)

    def test_scenario_corruption_reports_stable_id(self):
        self.records[0]['scenarioEvidence']['timeout']['actual']['observations']['status'] = 500
        report = harness.compare(self.manifest, self.records)
        failed = [r for r in report['results'] if r['result'] == 'FAIL']
        self.assertEqual(failed[0]['id'], self.records[0]['id'])
        self.assertEqual(failed[0]['differences'], ['timeout/status'])

    def test_invalid_revision_and_missing_observable_rejected(self):
        self.records[0]['goSha'] = 'main'
        with self.assertRaisesRegex(ValueError, 'goSha'):
            harness.compare(self.manifest, self.records)
        self.setUp()
        del self.records[0]['actual']['sql']
        with self.assertRaisesRegex(ValueError, 'incomplete actual'):
            harness.compare(self.manifest, self.records)

    def test_manifest_covers_plan_acceptance_ids(self):
        ids = [c['id'] for c in self.manifest['contracts']]
        harness_ids = [i for i in ids if i.startswith('harness.')]
        ac_ids = [i for i in ids if i.startswith('AC-')]
        self.assertEqual(len(harness_ids), 3)
        self.assertEqual(len(ac_ids), 5)
        for cid in ac_ids:
            self.assertRegex(cid, r'^AC-[0-9]:[0-9a-f]{64}$')
        # Full-manifest comparison passes: every entry carries owner, evidence,
        # a 40-hex revision, all scenarios and complete observations.
        self.assertEqual(harness.compare(self.manifest, self.records)['result'], 'PASS')

    def test_launcher_declares_fixed_harness_operations(self):
        # Static text check only: never execute the candidate launcher on host.
        launcher = (Path(__file__).parent / 'launcher').read_text()
        for operation in ('harness-go-vs-go', 'harness-corrupt-golden',
                          'harness-missing-coverage', 'harness-sql',
                          'harness-redis', 'harness-sink', 'harness-acceptance'):
            self.assertIn(operation, launcher)
        # All fourteen scenario input drivers must be declared; the collector
        # executes them with reset-separated captures.
        for scenario in ('fresh', 'legacy', 'auth-failure', 'timeout', 'replay',
                         'state-transition', 'va', 'qris', 'card',
                         'callback-duplicate', 'callback-late',
                         'callback-out-of-order', 'provider-timeout', 'email'):
            self.assertIn('harness-scenario-' + scenario, launcher)
        self.assertIn('"testOnly":false', launcher.replace(' ', ''))
        # Later phases stay denied; no host execution path exists.
        self.assertIn('unsupported phase; no fallback', launcher)
        # Fixture env must pass through to sealed Go, never be stripped.
        for key in ('RESEND_BASE_URL', 'RESEND_API_KEY', 'RESEND_FROM_EMAIL'):
            self.assertIn(key, launcher)
        # Scenario drivers are input-only: no observations or PASS in drivers.
        for marker in ('h_sc_fresh', 'h_sc_email', 'h_sc_va',
                       'h_sc_callback_duplicate', 'h_sc_timeout'):
            self.assertIn(marker, launcher)
        # Internal credential in scenario headers must equal the sealed child
        # environment credential, or billing rejects the driver with 401 before
        # any measured provider effect. Regression: a truncated credential once
        # caused exactly that silent 401.
        import re
        env_credentials = set(re.findall(
            r'INTERNAL_SERVICE_CREDENTIAL=([A-Za-z0-9._-]+)', launcher))
        header_credentials = set(re.findall(
            r'X-Internal-Service-Credential\\?":\\?"?([A-Za-z0-9._-]+)', launcher))
        self.assertEqual(len(env_credentials), 1)
        self.assertTrue(header_credentials)
        self.assertEqual(header_credentials, env_credentials)
        # Provider/callback drivers must be input-only transactions followed by
        # signed webhooks, never invented orders or empty signatures: every
        # webhook signature/reference/merchantOrderId resolves from measured
        # prior responses, and every callback merchantOrderId resolves from the
        # invoice the driver itself created.
        for name in ('va', 'qris', 'card', 'callback-duplicate',
                     'callback-late', 'callback-out-of-order'):
            self.assertRegex(
                launcher,
                r'h_sc_' + name.replace('-', '_')
                + r'[\s\S]*?/internal/billing/transactions'
                + r'[\s\S]*?/__fixture/callback'
                + r'[\s\S]*?/api/v1/billing/webhooks/duitku'
                + r'[\s\S]*?"signature":\{"response":\d+,"pointer":"/signature"\}')
        self.assertNotIn('"signature":""', launcher)
        self.assertIn('"/data/transaction_id"', launcher)
        # The duplicate driver must be an idempotent replay: the sealed billing
        # service re-claims the reconciliation job on a paid-callback replay, so
        # a paid/paid duplicate can never satisfy identical-SQL idempotence.
        # A failed/failed replay exercises the same duplicate-input path with a
        # terminal state the second delivery provably leaves untouched.
        self.assertRegex(
            launcher,
            r'h_sc_callback_duplicate[\s\S]*?"resultCode":"01"'
            + r'[\s\S]*?/api/v1/billing/webhooks/duitku'
            + r'[\s\S]*?"resultCode":"01"'
            + r'[\s\S]*?/api/v1/billing/webhooks/duitku')
        # The legacy driver must create its login subject first: a bare login
        # for an unknown address is a 401, not migrated legacy evidence.
        self.assertRegex(
            launcher,
            r'h_sc_legacy[\s\S]*?/api/v1/auth/register'
            + r'[\s\S]*?/api/v1/auth/login')
        # Every driver that registers a user must also log that user in: the
        # trusted bcrypt relation requires a measured successful login for
        # each persisted password hash, never a bare registration.
        for name in ('fresh', 'legacy', 'replay', 'state-transition', 'email'):
            self.assertRegex(
                launcher,
                r'h_sc_' + name.replace('-', '_')
                + r'[\s\S]*?/api/v1/auth/register'
                + r'[\s\S]*?/api/v1/auth/login')

    def test_phase_reports_bind_captures_and_invoke_controls(self):
        import hashlib
        import tempfile
        from unittest.mock import patch
        records = self.records[:1]
        manifest = dict(version=harness.VERSION, contracts=self.manifest['contracts'][:1])
        state = {key: hashlib.sha256(json.dumps(
            {name: scenario['expected']['observations'][key]
             for name, scenario in records[0]['scenarioEvidence'].items()},
            sort_keys=True, separators=(',', ':')).encode()).hexdigest()
                 for key in ('sql', 'redis', 'sink')}
        receipt: dict = dict(version='kel.collector-state/v1', planHash='b' * 64,
                       states={'expected': state, 'actual': state.copy()})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            golden = root / 'measure-unit-only'
            golden.mkdir()
            paths = {root / 'collector-measured-state.json': receipt,
                     golden / 'manifest.json': manifest, golden / 'records.json': records}
            for path, value in paths.items():
                path.write_text(json.dumps(value))
                path.chmod(0o444)
            # Unit fixtures only: simulate collector ownership; never launch a
            # candidate or claim these synthetic inputs as runtime evidence.
            real_lstat = Path.lstat
            def owned(path):
                info = real_lstat(path)
                from types import SimpleNamespace
                return SimpleNamespace(st_mode=info.st_mode, st_uid=0)
            try:
                with patch.object(Path, 'lstat', owned):
                    for operation in ('go-vs-go', 'sql', 'redis', 'sink', 'acceptance',
                                      'corrupt-golden', 'missing-coverage'):
                        with patch.object(harness, 'compare', wraps=harness.compare) as comparator:
                            report, code = harness.phase_report(operation, root)
                        self.assertGreater(comparator.call_count, 0)
                        self.assertEqual(code, int(operation in ('corrupt-golden', 'missing-coverage')))
                        for pair in report['casePairs'].values():
                            for side in ('expected', 'actual'):
                                self.assertEqual(pair[side]['state'], receipt['states'][side])
                        if operation == 'corrupt-golden':
                            self.assertGreaterEqual(comparator.call_count, 2)
                        if operation == 'missing-coverage':
                            self.assertGreaterEqual(comparator.call_count, 3)
                    receipt['states']['actual']['sql'] = 'c' * 64
                    target = root / 'collector-measured-state.json'
                    target.chmod(0o644)
                    target.write_text(json.dumps(receipt))
                    with self.assertRaisesRegex(ValueError, 'unsealed'):
                        harness.phase_report('go-vs-go', root)
                    target.chmod(0o444)
                    with self.assertRaisesRegex(ValueError, 'stale measured state'):
                        harness.phase_report('go-vs-go', root)
            finally:
                for path in paths:
                    path.chmod(0o644)
        with self.assertRaises(OSError):
            harness.phase_report('go-vs-go', Path(directory))

    def test_missing_each_provider_scenario_rejected(self):
        # Every provider/callback/email scenario must be measured; dropping any
        # single one is a fail-closed coverage gap, not a partial PASS.
        for name in ('va', 'qris', 'card', 'callback-duplicate',
                     'callback-late', 'callback-out-of-order',
                     'provider-timeout', 'email'):
            records = copy.deepcopy(self.records)
            records[0]['scenarios'].remove(name)
            with self.assertRaisesRegex(ValueError, 'missing scenarios'):
                harness.compare(self.manifest, records)
            records = copy.deepcopy(self.records)
            del records[0]['scenarioEvidence'][name]
            with self.assertRaisesRegex(ValueError, 'missing scenario evidence'):
                harness.compare(self.manifest, records)

    def test_same_capture_rejected_for_all_scenarios(self):
        # Copying one observation into both sides proves nothing; every scenario
        # requires two independent capture IDs.
        for name in sorted(harness.SCENARIOS):
            records = copy.deepcopy(self.records)
            scenario = records[0]['scenarioEvidence'][name]
            scenario['actual']['captureId'] = scenario['expected']['captureId']
            with self.assertRaisesRegex(ValueError, 'independent captures'):
                harness.compare(self.manifest, records)

    def test_each_scenario_corruption_reports_stable_id(self):
        # Corrupting any single scenario observable must FAIL with the exact
        # stable contract ID and the scenario/observable path.
        for name in ('timeout', 'va', 'callback-duplicate', 'email'):
            records = copy.deepcopy(self.records)
            records[0]['scenarioEvidence'][name]['actual']['observations']['status'] = 500
            report = harness.compare(self.manifest, records)
            self.assertEqual(report['result'], 'FAIL')
            failed = [r for r in report['results'] if r['result'] == 'FAIL']
            self.assertEqual(failed[0]['id'], self.records[0]['id'])
            self.assertEqual(failed[0]['differences'], [name + '/status'])


if __name__ == '__main__':
    unittest.main()
