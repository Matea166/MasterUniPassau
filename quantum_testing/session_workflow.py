"""A single IBM Runtime session for a complete learning-only experiment plan."""
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
import json
import hashlib
from importlib.metadata import version
import platform
from pathlib import Path
import sys
from time import time_ns
from zipfile import ZipFile, ZIP_DEFLATED

import numpy as np
import torch

from quantum_testing.workflow import (
    ROOT, EXPERIMENTS, default_trials, digest, write_json, prepare_dataset, export_matrices, validate_matrix,
)
from quantum_testing.run_reports import event, failure_report, summary
from bnslqa.solvers import qaoa_solver
from bnslqa.solvers.qubo_matrix import calcQUBOMatrix
from bnslqa.solvers.solver_utils import getData, sample_violations

DEFAULTS = dict(trials=None, depth=1, maxiter=30, shots=1024, final_shots=1024, seed=42)


def load_plan(path):
    document = json.loads(Path(path).read_text())
    if not isinstance(document, dict) or set(document) != {'experiments'}:
        raise ValueError('Plan must contain only an experiments list.')
    entries = document['experiments']
    if not isinstance(entries, list) or not entries:
        raise ValueError('Experiment list must not be empty.')
    result = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or set(entry) - ({'dataset'} | set(DEFAULTS)):
            raise ValueError(f'Experiment {index}: unknown settings.')
        if entry.get('dataset') not in EXPERIMENTS:
            raise ValueError(f'Experiment {index}: unknown dataset.')
        settings = dict(DEFAULTS, **entry)
        if 'trials' not in entry:
            settings['trials'] = default_trials(entry['dataset'])
        for key in DEFAULTS:
            if type(settings[key]) is not int or settings[key] < (0 if key == 'seed' else 1):
                raise ValueError(f'Experiment {index}: invalid {key}.')
        if settings['maxiter'] < 2 * settings['depth'] + 2:
            raise ValueError(f'Experiment {index}: maxiter must be >= 2 * depth + 2.')
        result.append(settings)
    return result


def prepare_plan(path, output_dir):
    """Snapshot every dataset and compute each QUBO once before any IBM access."""
    settings = load_plan(path)
    output = output_dir.resolve() / f'session_{time_ns()}'
    output.mkdir(parents=True)
    plan = dict(schema_version=1, purpose='hardware testing only', execution_mode='session',
                status='preparing', created_at_utc=datetime.now(timezone.utc).isoformat(),
                experiments=[], session_id=None)
    write_json(output / 'session.json', plan)
    event(output, 'preparation_started')
    try:
        for index, config in enumerate(settings, 1):
            folder = output / f"{index:02d}_{config['dataset']}"
            folder.mkdir()
            print(f"Preparing {index}/{len(settings)}: {config['dataset']}", flush=True)
            data = prepare_dataset(config['dataset'], folder)
            examples, n, states, name, _ = getData(str(folder / 'solver_input.txt'))
            with (folder / 'qubo.log').open('w') as log, redirect_stdout(log), redirect_stderr(log):
                Q, indices, _ = calcQUBOMatrix(examples, n, states)
            matrix = torch.tensor(Q)
            Q = matrix.numpy().astype(float)
            np.save(folder / 'qubo.npy', Q, allow_pickle=False)
            problem = dict(file='qubo.npy', sha256=digest(folder / 'qubo.npy'),
                           dataset=name, variable_order=indices,
                           qubo_sha256=hashlib.sha256(np.asarray(Q, dtype='<f8').tobytes()).hexdigest(),
                           qubo_coefficient_dtype=str(matrix.dtype))
            manifest = dict(schema_version=1, purpose='hardware testing only', status='prepared',
                            backend='ibm', execution_mode='session', data=data,
                            python=platform.python_version(),
                            versions={name:version(name) for name in ['qiskit','qiskit-ibm-runtime','numpy','scipy','torch','pgmpy']},
                            trials=config['trials'], depth=config['depth'], max_evaluations=config['maxiter'],
                            shots=config['shots'], final_shots=config['final_shots'], seed=config['seed'],
                            max_ibm_jobs=config['trials'] * (config['maxiter'] + 1),
                            source_sha256={str(p.relative_to(ROOT)): digest(p) for p in [
                                *sorted((ROOT / 'bnsl-qa/bnslqa').rglob('*.py')),
                                ROOT / 'bnsl/datasets/prepared.py',
                                ROOT / 'quantum_testing/workflow.py', ROOT / 'quantum_testing/run_reports.py',
                                ROOT / 'bnsl/datasets/grouping_nhanes.py', ROOT / 'bnsl/datasets/grouping_tpcds.py',
                                Path(__file__).resolve()]},
                            problem=problem, trial_results=[])
            checkpoint(folder, manifest, [])
            plan['experiments'].append(dict(folder=folder.name, settings=config))
            event(output, 'experiment_prepared', experiment=folder.name)
            write_json(output / 'session.json', plan)
        plan['max_ibm_jobs'] = sum(c['trials'] * (c['maxiter'] + 1) for c in settings)
        plan['status'] = 'prepared'
    except (Exception, KeyboardInterrupt) as error:
        plan.update(status='failed', error=str(error))
        failure_report(output, plan, error, stage='preparation')
        raise
    finally:
        write_json(output / 'session.json', plan)
        summary(output, plan)
        if plan['status']=='failed':
            archive(output)
    return output


def checkpoint(folder, manifest, matrices):
    manifest['accepted_trials'] = len(matrices)
    manifest['unique_graphs'] = export_matrices(folder, matrices)
    manifest['matrix_sha256'] = digest(folder / 'unique_adjacency_matrix.txt')
    manifest['trial_matrices_sha256'] = digest(folder / 'adjacency_matrix.txt')
    write_json(folder / 'run.json', manifest)


def read_prepared(output):
    plan = json.loads((output / 'session.json').read_text())
    if plan['status'] != 'prepared':
        raise ValueError('Only a prepared plan can run. Executed/interrupted sessions are not automatically resubmitted.')
    if not plan['experiments']:
        raise ValueError('Prepared plan has no experiments.')
    items = []
    for entry in plan['experiments']:
        if Path(entry['folder']).name != entry['folder']:
            raise ValueError('Invalid experiment folder.')
        folder = output / entry['folder']
        manifest = json.loads((folder / 'run.json').read_text())
        if manifest['status'] != 'prepared' or manifest['trial_results']:
            raise ValueError('Experiment has already started; refusing automatic resubmission.')
        frozen_hash = manifest['data'].get('prepared_manifest_sha256')
        if frozen_hash and digest(folder / 'prepared_manifest.json') != frozen_hash:
            raise ValueError('Prepared input manifest checksum mismatch.')
        for name, checksum in manifest['data']['files_sha256'].items():
            if Path(name).name != name or digest(folder / name) != checksum:
                raise ValueError(f'Dataset/workload checksum mismatch: {name}')
        problem = manifest['problem']
        if problem['file'] != 'qubo.npy' or digest(folder / problem['file']) != problem['sha256']:
            raise ValueError('Prepared QUBO checksum mismatch.')
        Q = np.load(folder / problem['file'], allow_pickle=False)
        width = manifest['data']['qubits']
        if Q.shape != (width, width) or not np.isfinite(Q).all():
            raise ValueError('Invalid prepared QUBO.')
        # Revalidate settings before authentication or session creation.
        config = entry['settings']
        if any(type(config[k]) is not int or config[k] < (0 if k == 'seed' else 1) for k in DEFAULTS):
            raise ValueError('Invalid prepared experiment settings.')
        if config['maxiter'] < 2 * config['depth'] + 2:
            raise ValueError('Invalid prepared optimizer budget.')
        expected = dict(dataset=manifest['data']['experiment'], trials=manifest['trials'],
                        depth=manifest['depth'], maxiter=manifest['max_evaluations'],
                        shots=manifest['shots'], final_shots=manifest['final_shots'], seed=manifest['seed'])
        if config != expected:
            raise ValueError('Prepared experiment settings differ from the saved manifest; prepare a new plan.')
        items.append((folder, manifest, config, Q))
    if plan['max_ibm_jobs'] != sum(c['trials'] * (c['maxiter'] + 1) for _, _, c, _ in items):
        raise ValueError('Prepared job budget differs from the experiment list.')
    return plan, items


def run_session(args):
    """Prepare/compile first; use one session and sampler for the entire plan."""
    if type(args.max_time) is not int or args.max_time < 1:
        raise ValueError('Session max_time must be a positive number of seconds.')
    output = args.prepared.resolve() if args.prepared else prepare_plan(args.plan, args.output_dir)
    print(f'Session plan: {output}', flush=True)
    plan, items = read_prepared(output)
    plan['requested_max_time_seconds'] = args.max_time
    write_json(output / 'session.json', plan)
    summary(output, plan)
    if args.dry_run:
        print(f"Prepared {len(items)} experiments; at most {plan['max_ibm_jobs']} IBM jobs; no authentication or submission.")
        archive(output)
        return 0
    token = ''
    console = sys.stdout
    session = None
    current = None
    plan.update(status='compiling', max_time_seconds=args.max_time,
                started_at_utc=datetime.now(timezone.utc).isoformat())
    write_json(output / 'session.json', plan)
    event(output, 'compilation_started')
    try:
        from qiskit_ibm_runtime import Session, SamplerV2
        from qiskit import qpy

        if args.ibm_api_key_file:
            token = args.ibm_api_key_file.read_text().strip()
            if not token:
                raise ValueError('IBM API key file is empty.')
        with (output / 'session.log').open('a', buffering=1) as log, redirect_stdout(log), redirect_stderr(log):
            backend = qaoa_solver.select_ibm_backend(max(len(Q) for _, _, _, Q in items),
                        args.ibm_backend or 'auto', args.ibm_api_key_file, args.ibm_instance)
            plan['ibm_backend'] = backend.name
            prepared = []
            # No session exists while datasets, QUBOs or circuits are prepared.
            for folder, manifest, config, Q in items:
                manifest['compiled_trials'] = []
                for trial in range(1, config['trials'] + 1):
                    seed = config['seed'] + trial - 1
                    circuit, angles, scale, offset = qaoa_solver.build_circuit(Q, config['depth'])
                    compiled, info = qaoa_solver.compile_ibm(circuit, backend, seed)
                    circuit_file = folder / f'trial_{trial}_compiled.qpy'
                    with circuit_file.open('wb') as handle:
                        qpy.dump(compiled, handle)
                    manifest['compiled_trials'].append(dict(trial=trial, seed=seed,
                        circuit_file=circuit_file.name, circuit_sha256=digest(circuit_file), **info))
                    prepared.append((folder, manifest, config, Q, trial, compiled, angles, scale, offset, info))
                checkpoint(folder, manifest, [])
            plan['status'] = 'opening_session'
            write_json(output / 'session.json', plan)
            session = Session(backend=backend, max_time=args.max_time)
            plan['session_id'] = session.session_id
            if not plan['session_id']:
                raise ValueError('IBM did not return a hardware session ID.')
            plan['status'] = 'running'
            write_json(output / 'session.json', plan)
            print(f"Shared IBM session: {plan['session_id']} on {backend.name}", file=console, flush=True)
            event(output, 'session_opened', session_id=plan['session_id'], backend=backend.name)
            sampler = SamplerV2(mode=session)
            graphs = {str(folder): [] for folder, _, _, _ in items}
            for folder, manifest, config, Q, trial, compiled, angles, scale, offset, info in prepared:
                current = folder, manifest
                print(f"{folder.name}: QPU trial {trial}/{config['trials']}", file=console, flush=True)
                manifest.update(status='running', session_id=plan['session_id'], ibm_backend=backend.name)
                record = dict(trial=trial, seed=config['seed'] + trial - 1,
                              file=f'trial_{trial}.json', status='running', session_id=plan['session_id'])
                manifest['trial_results'].append(record)
                write_json(folder / 'run.json', manifest)
                plan['current_trial'] = dict(folder=folder.name, trial=trial)
                write_json(output / 'session.json', plan)
                event(output, 'trial_started', experiment=folder.name, trial=trial, session_id=plan['session_id'])
                metadata = dict(dataset=manifest['problem']['dataset'],
                    dataset_sha256=manifest['data']['files_sha256']['solver_input.txt'],
                    qubo_sha256=manifest['problem']['qubo_sha256'],
                    qubo_coefficient_dtype=manifest['problem']['qubo_coefficient_dtype'],
                    variable_order=manifest['problem']['variable_order'],
                    execution_mode='session', session_id=plan['session_id'])
                result_path = folder / record['file']
                def submitted(job):
                    qaoa_solver.write_result(result_path, dict(metadata, status='submitted', **job))
                    latest = job['execution']
                    record['last_job_id'] = latest['job_id']
                    write_json(folder / 'run.json', manifest)
                    event(output, 'job_submitted', experiment=folder.name, trial=trial,
                          session_id=plan['session_id'], job_id=latest['job_id'],
                          phase=latest['phase'], evaluation=latest['evaluation'])
                    print(f"IBM session {plan['session_id']}; job {latest['job_id']}", flush=True)
                def completed(job):
                    qaoa_solver.write_result(result_path, dict(metadata, status='running', **job))
                    latest = job['execution']
                    record['last_completed_job_id'] = latest['job_id']
                    write_json(folder / 'run.json', manifest)
                    event(output, 'job_completed', experiment=folder.name, trial=trial,
                          session_id=plan['session_id'], job_id=latest['job_id'],
                          phase=latest['phase'], evaluation=latest['evaluation'])
                info = dict(info, execution_mode='session', session_id=plan['session_id'])
                indices = [tuple(x) for x in manifest['problem']['variable_order']]
                n = len(manifest['data']['columns'])
                with (folder / f'trial_{trial}.log').open('w', buffering=1) as trial_log, redirect_stdout(trial_log), redirect_stderr(trial_log):
                    result = qaoa_solver.solve(Q, reps=config['depth'], maxiter=config['maxiter'],
                        shots=config['shots'], final_shots=config['final_shots'], seed=record['seed'],
                        sample_validator=lambda bits: sample_violations(bits, indices, n),
                        ibm_backend=backend.name, on_submit=submitted, on_checkpoint=completed,
                        ibm_execution=(compiled, angles, scale, offset, sampler, info))
                result.update(metadata, adjacency_matrix=None)
                if result['best_bits'] is not None:
                    adjacency = qaoa_solver.adjacency_from_bits(result['best_bits'], indices, n)
                    result['adjacency_matrix'] = validate_matrix(adjacency, n)
                    graphs[str(folder)].append(result['adjacency_matrix'])
                qaoa_solver.write_result(result_path, result)
                record['status'] = result['status']
                if trial == config['trials']:
                    count = len(graphs[str(folder)])
                    manifest['status'] = ('completed' if count == config['trials'] else
                        'completed_with_rejections' if count else 'no_valid_graph')
                checkpoint(folder, manifest, graphs[str(folder)])
                event(output, 'trial_finished', experiment=folder.name, trial=trial, status=result['status'],
                      violations=result['constraint_violations'])
                summary(output, plan)
                print(f"{folder.name}: trial {trial} {result['status']}", file=console, flush=True)
                current = None
            accepted = sum(manifest['accepted_trials'] for _, manifest, _, _ in items)
            requested = sum(config['trials'] for _, _, config, _ in items)
            plan['status'] = ('completed' if accepted == requested else
                             'completed_with_rejections' if accepted else 'no_valid_graph')
    except (Exception, KeyboardInterrupt) as error:
        plan.update(status='failed', error=str(error).replace(token, '[REDACTED]') if token else str(error))
        failure_report(output, plan, error, current=current, token=token)
    finally:
        if session is not None:
            try:
                session.close()
                plan['session_close_status'] = 'closed_to_new_jobs'
                event(output, 'session_closed_to_new_jobs', session_id=plan.get('session_id'))
            except Exception as error:
                plan.update(status='failed', session_close_status='close_failed',
                            close_error=str(error).replace(token, '[REDACTED]') if token else str(error))
                event(output, 'session_close_failed', message=plan['close_error'])
                if not (output/'failure.json').is_file():
                    failure_report(output, plan, error, token=token, stage='session_close')
        if token:
            for path in list(output.rglob('*.log')) + list(output.rglob('*.json')):
                path.write_text(path.read_text().replace(token, '[REDACTED]'))
        plan['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
        write_json(output / 'session.json', plan)
        summary(output, plan)
        event(output, 'run_finished', status=plan['status'])
        archive(output)
    print(f"Status: {plan['status']}; session: {plan.get('session_id')}; return ZIP: {output.with_suffix('.zip')}")
    if plan.get('error'):
        print(plan['error'], file=sys.stderr)
    return 0 if plan['status'] in ('completed', 'completed_with_rejections') else 1


def archive(output):
    # Replace the offline preview archive after execution; never include the key file.
    with ZipFile(output.with_suffix('.zip'), 'w', ZIP_DEFLATED) as bundle:
        for path in sorted(output.rglob('*')):
            if path.is_file():
                bundle.write(path, output.name + '/' + str(path.relative_to(output)))
