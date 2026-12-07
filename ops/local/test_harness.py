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
        self.assertIn('"testOnly":false', launcher.replace(' ', ''))
        # Later phases stay denied; no host execution path exists.
        self.assertIn('unsupported phase; no fallback', launcher)


if __name__ == '__main__':
    unittest.main()
