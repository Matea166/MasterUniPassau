"""Handoff behavior tests; IBM execution is mocked and never submitted."""
from contextlib import redirect_stdout, redirect_stderr
import csv
import io
import json
import os
import shutil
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
        cache = patch.dict(os.environ, PREPARED_DATASETS_DIR=str(self.root / 'prepared'))
        cache.start()
        self.addCleanup(cache.stop)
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
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['jobs'][0]['result_status'], 'unavailable')
        failure = json.loads((run / 'failure.json').read_text())
        self.assertEqual(failure['error_type'], 'RuntimeError')
        self.assertEqual(failure['job_id'], 'pending-job')
        self.assertEqual(failure['trial'], 1)
        self.assertIn('RuntimeError', (run / 'failure.log').read_text())
        self.assertIn('retrieval failed', failure['traceback'])
        with ZipFile(run.with_suffix('.zip')) as archive:
            self.assertIn(run.name + '/failure.json', archive.namelist())
            self.assertIn(run.name + '/failure.log', archive.namelist())
            for name in archive.namelist():
                self.assertNotIn(secret.encode(), archive.read(name))
        self.assertEqual(self.args.ibm_api_key_file.read_text(), secret)

    def test_professor_plan_preserves_dataset_trials_and_accepts_overrides(self):
        from quantum_testing.session_workflow import load_plan
        plan = self.root / 'defaults.json'
        datasets = ['wetgrass_100', 'wetgrass_10000', 'nhanes',
                    'market_basket_100', 'market_basket_10000', 'tpcds_store_sales']
        plan.write_text(json.dumps({'experiments': [dict(dataset=d) for d in datasets]}))
        self.assertEqual([e['trials'] for e in load_plan(plan)], [30,20,10,30,20,5])
        plan.write_text(json.dumps({'experiments': [dict(dataset='wetgrass_100', trials=2),
                                                   dict(dataset='tpcds_store_sales', trials=3)]}))
        self.assertEqual([e['trials'] for e in load_plan(plan)], [2,3])
        self.assertEqual(workflow.default_trials('wetgrass_100'), 30)
        self.assertEqual(workflow.default_trials('tpcds_store_sales'), 5)
        plan.write_text(json.dumps({'experiments': [dict(dataset='nhanes', trials=0)]}))
        with self.assertRaisesRegex(ValueError, 'invalid trials'):
            load_plan(plan)

    def session_plan(self):
        plan = self.root / 'plan.json'
        plan.write_text(json.dumps({'experiments': [
            dict(dataset='wetgrass_100',trials=1,depth=1,maxiter=4,shots=32,final_shots=64),
            dict(dataset='nhanes',trials=2,depth=1,maxiter=4,shots=32,final_shots=64)]}))
        return SimpleNamespace(plan=plan, prepared=None, output_dir=self.root / 'sessions',
            max_time=1200, ibm_backend='test-device', ibm_instance=None,
            ibm_api_key_file=None, dry_run=False)

    def execute_session(self, args, fail_job=None, deny_session=False):
        from qiskit.providers.fake_provider import GenericBackendV2
        from unittest.mock import MagicMock
        from quantum_testing.session_workflow import run_session

        backend = GenericBackendV2(26, basis_gates=['id','rz','sx','x','cx'], seed=42)
        jobs = []
        def run(circuits, shots):
            self.assertEqual(circuits[0].num_clbits, 26)
            self.assertEqual(circuits[0].num_parameters, 0)
            job = MagicMock()
            job.job_id.return_value = 'session-job-' + str(len(jobs))
            bits = [0]*12 + [0,1]*4 + [1]*6
            job.result.return_value = [SimpleNamespace(data=SimpleNamespace(
                meas=SimpleNamespace(get_counts=lambda: {''.join(map(str,bits[::-1])): shots})))]
            job.metrics.return_value = {}
            job.usage.return_value = .1
            if len(jobs) == fail_job:
                job.result.side_effect = RuntimeError('session expired during retrieval')
            jobs.append(job)
            return job
        with patch('qiskit_ibm_runtime.QiskitRuntimeService') as service, \
             patch('qiskit_ibm_runtime.Session') as session_class, \
             patch('qiskit_ibm_runtime.SamplerV2') as sampler, \
             patch('qiskit_aer.AerSimulator', side_effect=AssertionError('No Aer')), \
             patch('qiskit_aer.primitives.SamplerV2', side_effect=AssertionError('No Aer')), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            service.return_value.backend.return_value = backend
            session_class.return_value.session_id = 'shared-session-77'
            if deny_session:
                session_class.side_effect = RuntimeError('instance does not support sessions')
            sampler.return_value.run.side_effect = run
            code = run_session(args)
            if not deny_session:
                self.assertEqual(sampler.call_args.kwargs['mode'], session_class.return_value)
                session_class.return_value.close.assert_called_once()
            self.assertEqual(session_class.call_count, 1)
        output = args.prepared if args.prepared else next(args.output_dir.glob('session_*/session.json')).parent
        return code, output, json.loads((output / 'session.json').read_text()), jobs

    def test_all_experiments_and_trials_share_one_session_and_remain_importable(self):
        from quantum_testing import session_workflow
        args = self.session_plan()
        # Offline preparation must not authenticate or create a session.
        args.dry_run = True
        with patch('qiskit_ibm_runtime.QiskitRuntimeService', side_effect=AssertionError('No auth')), \
             patch('qiskit_ibm_runtime.Session', side_effect=AssertionError('No session')), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(session_workflow.run_session(args), 0)
        output = next(args.output_dir.glob('session_*/session.json')).parent
        args.plan = None
        args.prepared = output
        args.dry_run = False
        # A changed QUBO must be rejected before a session or result is created.
        qubo = output / '01_wetgrass_100/qubo.npy'
        original = qubo.read_bytes()
        qubo.write_bytes(original + b'changed')
        with self.assertRaisesRegex(ValueError, 'QUBO checksum'):
            session_workflow.run_session(args)
        self.assertEqual(json.loads((output/'session.json').read_text())['status'], 'prepared')
        qubo.write_bytes(original)
        saved_plan = (output/'session.json').read_bytes()
        changed_plan = json.loads(saved_plan)
        changed_plan['experiments'][0]['settings']['maxiter'] = 8
        workflow.write_json(output/'session.json',changed_plan)
        with self.assertRaisesRegex(ValueError,'settings differ'):
            session_workflow.run_session(args)
        (output/'session.json').write_bytes(saved_plan)
        code, output, plan, jobs = self.execute_session(args)
        self.assertEqual(code,0)
        self.assertEqual(plan['status'],'completed')
        self.assertEqual(plan['session_id'],'shared-session-77')
        self.assertEqual(plan['session_close_status'],'closed_to_new_jobs')
        self.assertEqual(plan['max_time_seconds'],1200)
        self.assertEqual(plan['max_ibm_jobs'],15)
        saved_jobs=[]
        for entry, count in zip(plan['experiments'], [1,2]):
            folder=output / entry['folder']
            manifest, matrices=workflow.load_returned_run(folder)
            self.assertEqual(manifest['accepted_trials'],count)
            self.assertEqual(manifest['session_id'],'shared-session-77')
            self.assertEqual(len(matrices),1)
            for record in manifest['trial_results']:
                result=json.loads((folder/record['file']).read_text())
                self.assertEqual(result['session_id'],'shared-session-77')
                self.assertEqual(result['parameter_training'],'IBM QPU sampling')
                self.assertIsNone(result['aer_noise'])
                self.assertEqual([j['phase'] for j in result['jobs']],['training']*result['evaluations']+['final'])
                self.assertTrue(all(j['session_id']=='shared-session-77' for j in result['jobs']))
                saved_jobs.extend(j['job_id'] for j in result['jobs'])
            with redirect_stdout(io.StringIO()):
                self.assertEqual(workflow.evaluate(folder,self.root/'inference'),0)
        self.assertEqual(saved_jobs,[job.job_id() for job in jobs])
        events=[json.loads(line) for line in (output/'events.jsonl').read_text().splitlines()]
        self.assertEqual([e['job_id'] for e in events if e['event']=='job_completed'],saved_jobs)
        self.assertEqual(json.loads((output/'summary.json').read_text())['status'],'completed')
        self.assertTrue((output/'SUMMARY.md').is_file())
        mapping=json.loads((output/'02_nhanes/encoding.json').read_text())
        self.assertEqual(mapping['variables']['BMXBMI']['groups']['2'],[25.,30.])
        with self.assertRaisesRegex(ValueError,'not automatically resubmitted'):
            session_workflow.run_session(args)

    def test_session_failure_preserves_completed_experiment_and_pending_job(self):
        args=self.session_plan()
        # Complete WetGrass and one NHANES trial, then fail retrieval on the
        # third training evaluation of NHANES trial two.
        code, output, plan, jobs=self.execute_session(args,fail_job=12)
        self.assertEqual(code,1)
        self.assertEqual(plan['status'],'failed')
        self.assertEqual(plan['session_close_status'],'closed_to_new_jobs')
        first,_=workflow.load_returned_run(output/'01_wetgrass_100')
        self.assertEqual(first['accepted_trials'],1)
        child=output/'02_nhanes'
        second=json.loads((child/'run.json').read_text())
        self.assertEqual(second['status'],'failed')
        self.assertEqual(second['accepted_trials'],1)
        result=json.loads((child/'trial_2.json').read_text())
        self.assertEqual(result['status'],'failed')
        self.assertEqual(result['jobs'][-1]['job_id'],'session-job-12')
        self.assertEqual(result['jobs'][-1]['result_status'],'unavailable')
        self.assertEqual(result['jobs'][-1]['session_id'],'shared-session-77')
        self.assertEqual(len(result['history']),2)
        self.assertEqual([sum(h['counts'].values()) for h in result['history']],[32,32])
        self.assertEqual(len(jobs),13)
        report=json.loads((output/'failure.json').read_text())
        self.assertEqual((report['experiment'],report['trial'],report['job_id']),('02_nhanes',2,'session-job-12'))
        self.assertIn('session expired',report['message'])
        self.assertIn('RuntimeError',(output/'failure.log').read_text())
        totals=json.loads((output/'summary.json').read_text())
        self.assertEqual(totals['experiments'][1]['accepted'],1)
        self.assertEqual(totals['experiments'][1]['failed'],1)
        with self.assertRaisesRegex(ValueError,'failed'):
            workflow.evaluate(child,self.root/'rejected-inference')
        self.assertFalse((self.root/'rejected-inference').exists())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(workflow.evaluate(child,self.root/'partial-inference',allow_partial=True),0)
        inference=json.loads(next((self.root/'partial-inference').glob('*/inference.json')).read_text())
        self.assertTrue(inference['partial'])
        self.assertEqual(inference['source_status'],'failed')
        self.assertEqual(inference['planned_trials'],2)
        self.assertEqual(inference['accepted_trials'],1)
        with ZipFile(output.with_suffix('.zip')) as bundle:
            self.assertIsNone(bundle.testzip())
            self.assertTrue(any(n.endswith('/02_nhanes/trial_2.json') for n in bundle.namelist()))
            self.assertTrue(any(n.endswith('/failure.log') for n in bundle.namelist()))
            self.assertTrue(any(n.endswith('/02_nhanes/encoding.json') for n in bundle.namelist()))

    def test_unavailable_session_does_not_fall_back_to_ordinary_jobs(self):
        code, output, plan, jobs=self.execute_session(self.session_plan(),deny_session=True)
        self.assertEqual(code,1)
        self.assertEqual(plan['status'],'failed')
        self.assertIn('does not support sessions',plan['error'])
        self.assertEqual(jobs,[])
        self.assertEqual(list(output.glob('*/trial_*.json')),[])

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


    def test_frozen_inputs_are_shared_with_pipeline_and_corruption_stops_reuse(self):
        from bnsl.datasets import prepared

        hardware = self.root / 'hardware'
        hardware.mkdir()
        info = workflow.prepare_dataset('wetgrass_100', hardware)
        cache = self.root / 'prepared/wetgrass_100'
        original_manifest = (cache / 'manifest.json').read_bytes()
        expected_csv = (hardware / 'dataset.csv').read_bytes()
        expected_txt = (hardware / 'solver_input.txt').read_bytes()

        # The regular pipeline stages the same inputs at its established paths.
        pipeline = self.root / 'pipeline'
        for name in ['config/wetgrass_100.env', 'bnsl-qa/problems/WetGrass.json', 'workloads/wetgrass.csv']:
            target = pipeline / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(workflow.ROOT / name, target)
        with patch.object(prepared, 'ROOT', pipeline):
            prepared.install_dataset('wetgrass_100')
        pipeline_csv = pipeline / 'bnsl/datasets/data/WetGrass_variance_zero.csv'
        pipeline_txt = pipeline / 'bnsl-qa/qa-datasets/WetGrass.txt'
        self.assertEqual(pipeline_csv.read_bytes(), expected_csv)
        self.assertEqual(pipeline_txt.read_bytes(), expected_txt)

        second = self.root / 'second_hardware'
        second.mkdir()
        second_info = workflow.prepare_dataset('wetgrass_100', second)
        self.assertEqual(second_info, info)
        self.assertEqual((second / 'dataset.csv').read_bytes(), expected_csv)
        self.assertEqual((second / 'solver_input.txt').read_bytes(), expected_txt)
        self.assertEqual((cache / 'manifest.json').read_bytes(), original_manifest)

        # Corruption must stop both consumers before either writes new inputs.
        (cache / 'dataset.csv').write_bytes(expected_csv + b'changed')
        rejected = self.root / 'rejected'
        rejected.mkdir()
        with self.assertRaisesRegex(ValueError, 'checksum mismatch.*dataset.csv'):
            workflow.prepare_dataset('wetgrass_100', rejected)
        with patch.object(prepared, 'ROOT', pipeline), self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            prepared.install_dataset('wetgrass_100')
        self.assertEqual(list(rejected.iterdir()), [])
        self.assertEqual(pipeline_csv.read_bytes(), expected_csv)
        self.assertEqual(pipeline_txt.read_bytes(), expected_txt)
        self.assertEqual((cache / 'manifest.json').read_bytes(), original_manifest)


if __name__ == '__main__':
    unittest.main()
