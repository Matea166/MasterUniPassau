"""Handoff behavior tests; IBM execution is mocked and never submitted."""
from contextlib import redirect_stdout, redirect_stderr
import csv
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from quantum_testing import workflow
from bnslqa.solvers import qaoa_solver


class QuantumHandoffTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.args = SimpleNamespace(dataset='nhanes', output_dir=self.root / 'runs',
            trials=2, depth=1, maxiter=4, shots=32, final_shots=64, seed=42,
            ibm_backend='test-hardware', ibm_instance=None, ibm_api_key_file=None, dry_run=False)

    def execute(self, sampler):
        # Empty DAG with valid parent-count and ordering helper bits, 26 bits.
        with patch.object(qaoa_solver, 'prepare_ibm', side_effect=lambda c,*a,**kw: (c,None,{'backend':'mock'})), \
             patch.object(qaoa_solver, 'sample_ibm', side_effect=sampler), \
             patch('qiskit_aer.AerSimulator', side_effect=AssertionError('No Aer allowed')), \
             patch('qiskit_aer.primitives.SamplerV2', side_effect=AssertionError('No Aer allowed')), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = workflow.learn(self.args)
        run = next(p for p in self.args.output_dir.iterdir() if p.is_dir())
        return code, run, json.loads((run / 'run.json').read_text())

    @staticmethod
    def valid_sample(circuit, sampler, shots, metadata, submitted):
        submitted(dict(backend='mock', job_id='mock-job', shots=shots))
        bits = [0] * 12 + [0, 1] * 4 + [1] * 6
        return {''.join(map(str,bits[::-1])): shots}, dict(backend='mock', job_id='mock-job')

    def test_returned_graphs_feed_existing_estimator_without_quantum_execution(self):
        code, run, manifest = self.execute(self.valid_sample)
        self.assertEqual(code, 0)
        self.assertEqual(manifest['status'], 'completed')
        self.assertEqual(manifest['accepted_trials'], 2)
        self.assertEqual(manifest['unique_graphs'], 1)
        self.assertEqual(manifest['data']['columns'], ['age_group','BMXBMI','RIAGENDR','DIQ010'])
        self.assertEqual(manifest['data']['rows'], 2278)
        self.assertEqual(json.loads((run / 'unique_adjacency_matrix.txt').read_text()), [[0]*4]*4)
        self.assertEqual((run / 'adjacency_matrix.txt').read_text().count('Solution adjacency matrix:'), 2)
        with ZipFile(run.with_suffix('.zip')) as archive:
            self.assertIsNone(archive.testzip())
            self.assertTrue(any(name.endswith('/dataset.csv') for name in archive.namelist()))
        with patch.object(qaoa_solver, 'main', side_effect=AssertionError('No solver during inference')), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(workflow.evaluate(run, self.root / 'estimates'), 0)
        result = next((self.root / 'estimates').glob('*/final_queries_cardinality.csv'))
        with result.open() as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 20)
        self.assertEqual(list(rows[0]), ['query_sql', 'Graph_1.png'])
        with (run / 'dataset.csv').open() as handle:
            actual = sum(float(row['DIQ010']) == 2 for row in csv.DictReader(handle))
        self.assertAlmostEqual(float(rows[0]['Graph_1.png']), actual)
        pipeline = self.root / 'pipeline'
        (pipeline / 'workloads').mkdir(parents=True)
        (pipeline / 'workloads/nhanes.csv').write_bytes((run / 'workload.csv').read_bytes())
        with patch.object(workflow, 'ROOT', pipeline), redirect_stdout(io.StringIO()):
            self.assertEqual(workflow.stage(run), 0)
        staged = next((pipeline / 'bnsl-qa/dispatch_output/solver_outputs/QAOA').iterdir())
        self.assertEqual((staged / 'adjacency_matrix.txt').read_bytes(), (run / 'adjacency_matrix.txt').read_bytes())
        self.assertEqual((staged / 'dataset.csv').read_bytes(), (run / 'dataset.csv').read_bytes())
        with patch.object(qaoa_solver, 'main', side_effect=AssertionError('No solver during inference')):
            for change in ('columns', 'data', 'matrix'):
                with self.subTest(change=change):
                    path = run / ('run.json' if change == 'columns' else 'dataset.csv' if change == 'data' else 'unique_adjacency_matrix.txt')
                    original = path.read_bytes()
                    if change == 'columns':
                        altered = json.loads(original)
                        altered['data']['columns'].reverse()
                        workflow.write_json(path, altered)
                    else:
                        path.write_bytes(original + b'\n')
                    try:
                        with self.assertRaisesRegex(ValueError, 'column order|checksum'):
                            workflow.evaluate(run, self.root / 'rejected')
                        self.assertFalse((self.root / 'rejected').exists())
                    finally:
                        path.write_bytes(original)

    def test_rejected_sample_is_preserved_and_not_exported(self):
        def invalid(circuit,sampler,shots,metadata,submitted):
            submitted(dict(backend='mock',job_id='rejected-job'))
            return {'0'*26:shots}, dict(backend='mock',job_id='rejected-job')
        code, run, manifest = self.execute(invalid)
        self.assertEqual(code, 1)
        self.assertEqual(manifest['status'], 'no_valid_graph')
        self.assertEqual(manifest['accepted_trials'], 0)
        self.assertEqual((run / 'unique_adjacency_matrix.txt').read_text(), '')
        result = json.loads((run / 'trial_1.json').read_text())
        self.assertEqual(result['rejected_bits'], [0]*26)
        self.assertIsNone(result['adjacency_matrix'])
        self.assertEqual(len(manifest['trial_results']), 2)
        with self.assertRaisesRegex(ValueError, 'no_valid_graph'):
            workflow.evaluate(run, self.root / 'rejected')
        self.assertFalse((self.root / 'rejected').exists())

    def test_interrupted_provider_retains_job_id_and_redacts_secret(self):
        secret = 'test-token-never-export'
        self.args.ibm_api_key_file = self.root / 'external-key'
        self.args.ibm_api_key_file.write_text(secret)
        def failed(circuit,sampler,shots,metadata,submitted):
            submitted(dict(backend='mock',job_id='pending-job'))
            print('provider error: ' + secret)
            raise RuntimeError('retrieval failed: ' + secret)
        code, run, manifest = self.execute(failed)
        self.assertEqual(code, 1)
        self.assertEqual(manifest['status'], 'failed')
        self.assertIn('[REDACTED]', manifest['error'])
        result = json.loads((run / 'trial_1.json').read_text())
        self.assertEqual(result['jobs'][0]['job_id'], 'pending-job')
        with ZipFile(run.with_suffix('.zip')) as archive:
            for name in archive.namelist():
                self.assertNotIn(secret.encode(), archive.read(name))
        self.assertEqual(self.args.ibm_api_key_file.read_text(), secret)

    def test_preparation_preserves_all_configured_dataset_domains(self):
        expected = {'wetgrass_100': (100,[2]*4), 'wetgrass_10000': (10000,[2]*4),
                    'market_basket_100': (100,[2]*6), 'market_basket_10000': (10000,[2]*6),
                    'nhanes': (2278,[2,4,2,3]), 'tpcds_store_sales': (10000,[5,5,4,4,5,4,4,7])}
        for experiment, (rows,states) in expected.items():
            with self.subTest(experiment=experiment):
                folder = self.root / experiment
                folder.mkdir()
                info = workflow.prepare_dataset(experiment, folder)
                self.assertEqual(info['rows'],rows)
                self.assertEqual(info['states'],states)
                self.assertTrue((folder/'dataset.csv').is_file())
                self.assertTrue((folder/'solver_input.txt').is_file())


if __name__ == '__main__':
    unittest.main()
