"""Optional hardware-testing workflow. Never imported by conference runners."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import time_ns
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'bnsl-qa')]

EXPERIMENTS = {
    'wetgrass_100': ('wetgrass', 'WetGrass_variance_zero', 100),
    'wetgrass_10000': ('wetgrass', 'WetGrass_10000', 10000),
    'market_basket_100': ('market_basket', 'DataMining_MarketBasket_100', 100),
    'market_basket_10000': ('market_basket', 'DataMining_MarketBasket_10000', 10000),
    'nhanes': ('nhanes', 'NHANES_age_prediction', None),
    'tpcds_store_sales': ('tpcds_store_sales', 'TPCDS_store_sales_10000', None),
}
CE_NAMES = {'wetgrass': 'WetGrass', 'market_basket': 'Market_Basket',
            'nhanes': 'NHANES', 'tpcds_store_sales': 'TPCDS'}


def default_trials(experiment):
    """Use the existing dataset budget without executing its shell config."""
    if experiment not in EXPERIMENTS:
        raise ValueError('Unknown dataset.')
    settings = {}
    for line in (ROOT / 'config' / f'{experiment}.env').read_text().splitlines():
        key, separator, value = line.partition('=')
        if separator:
            settings[key.strip()] = value.split('#', 1)[0].strip().strip('"').strip("'")
    # Prefer an explicit QAOA choice; otherwise retain the existing SA/headline
    # trial count. TPC-DS deliberately uses its SA_TRIALS budget.
    for key in ('QAOA_TRIALS', 'SA_TRIALS', 'HEADLINE_TRIALS'):
        if settings.get(key):
            count = int(settings[key])
            if count > 0:
                return count
            break
    raise ValueError(f'No positive configured trial count for {experiment}.')


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, data):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    temporary.replace(path)


def estimator(family):
    path = ROOT / 'bnsl-qa/cardinality_estimation' / f'cardinality_estimation_{CE_NAMES[family]}.py'
    spec = importlib.util.spec_from_file_location('handoff_ce_' + family, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare_dataset(experiment, output):
    """Use existing preparation code without PostgreSQL or repository writes."""
    import pandas as pd
    from bnslqa.solvers.solver_utils import getData

    family, csv_name, size = EXPERIMENTS[experiment]
    csv_path = output / 'dataset.csv'
    txt_path = output / 'solver_input.txt'
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT / 'bnsl-qa'), str(ROOT / 'bnsl')]))
    with (output / 'preparation.log').open('w') as log:
        def command(argv, **settings):
            subprocess.run([sys.executable, *argv], cwd=output, env=dict(env, **settings),
                           stdout=log, stderr=subprocess.STDOUT, check=True)
        if family == 'wetgrass':
            (output / 'qa-datasets').mkdir()
            solver_name = 'WetGrass' if size == 100 else 'WetGrass_10000'
            command(['-m', 'bnslqa', 'generate', str(ROOT / 'bnsl-qa/problems/WetGrass.json'),
                     '--size', str(size), '--expected', '--name', solver_name])
            shutil.move(output / f'qa-datasets/{solver_name}.txt', txt_path)
            (output / 'qa-datasets').rmdir()
            command([str(ROOT / 'bnsl/datasets/txt_to_csv_wetgrass.py')],
                    INPUT_TXT_FILE=str(txt_path), OUTPUT_CSV_FILE=str(csv_path))
            columns = ['cloud', 'sprinkler', 'rain', 'wetgrass']
        else:
            if family == 'market_basket':
                command([str(ROOT / 'bnsl/datasets/gen_synthetic_csv_market_basket.py')],
                        NUM_ROWS=str(size), CSV_FILENAME=str(csv_path))
                command([str(ROOT / 'bnsl-qa/Market_Basket_synthetic_data_gen.py')],
                        CSV_FILENAME=str(csv_path), OUTPUT_FILE=str(txt_path))
            else:
                shutil.copyfile(ROOT / f'bnsl/datasets/data/{csv_name}.csv', csv_path)
                if family == 'nhanes':
                    command([str(ROOT / 'bnsl-qa/Nhanes_csv_to_txt.py')],
                            CSV_FILENAME=str(csv_path), OUTPUT_FILE=str(txt_path),
                            MAPPING_DIR=str(output / 'mappings'))
                else:
                    command([str(ROOT / 'bnsl-qa/Tpcds_csv_to_txt.py'),
                             '--input', str(csv_path), '--output', str(txt_path)])
            if family == 'market_basket':
                columns = list(pd.read_csv(csv_path, nrows=0).columns)
            elif family == 'nhanes':
                from bnsl.datasets.grouping_nhanes import COLUMNS
                columns = list(COLUMNS)
            else:
                from bnsl.datasets.grouping_tpcds import COLUMNS
                columns = list(COLUMNS)
    examples, n, states, _, _ = getData(str(txt_path))
    # Snapshot the CSV and workload used for later inference on another computer.
    shutil.copyfile(ROOT / f'workloads/{family}.csv', output / 'workload.csv')
    width = n * (n - 1) + 2 * n + n * (n - 1) // 2
    save_encoding(output, family, columns, states)
    return dict(experiment=experiment, family=family, csv_name=csv_name,
                columns=columns, states=states, rows=len(examples), qubits=width,
                matrix_convention='row = parent, column = child; 1 means parent -> child',
                files_sha256={name: digest(output / name) for name in
                              ['dataset.csv', 'solver_input.txt', 'workload.csv', 'encoding.json']})



def save_encoding(output, family, columns, states):
    """Snapshot the production code-to-category/group definitions for the handoff."""
    import pandas as pd

    mapping = dict(columns=columns, state_counts=states, variables={})
    if family == 'nhanes':
        from bnsl.datasets.grouping_nhanes import category_mappings, BMI_BINS
        categories = category_mappings(pd.read_csv(output / 'dataset.csv'))
        for column, values in categories.items():
            mapping['variables'][column] = dict(state_values={str(code): value.item() if hasattr(value,'item') else value
                                                            for code,value in values.items()})
        mapping['variables']['BMXBMI'] = dict(interval='left inclusive, right exclusive',
            groups={str(code): [left,right] for code,(left,right) in enumerate(zip(BMI_BINS,BMI_BINS[1:]))})
    elif family == 'tpcds_store_sales':
        import math
        from bnsl.datasets.grouping_tpcds import DOMAINS
        bound = lambda value: str(value) if math.isinf(value) else value
        for column,(scale,groups) in DOMAINS.items():
            mapping['variables'][column] = dict(scale=scale, interval='inclusive scaled-integer bounds',
                groups={str(code): [bound(left),bound(right)] for code,(left,right) in enumerate(groups)},
                missing_state=len(groups))
    elif family == 'wetgrass':
        problem=json.loads((ROOT/'bnsl-qa/problems/WetGrass.json').read_text())
        for column,variable in zip(columns,problem['variables'].values()):
            mapping['variables'][column] = dict(state_values=dict(enumerate(variable['states'])))
    else:
        mapping['variables']={column: dict(state_values={0:0,1:1}) for column in columns}
    write_json(output/'encoding.json',mapping)

def validate_matrix(matrix, n):
    import networkx as nx
    import numpy as np
    array = np.asarray(matrix)
    if array.shape != (n, n) or not np.isin(array, [0, 1]).all():
        raise ValueError(f'Expected a {n} by {n} binary adjacency matrix.')
    graph = nx.from_numpy_array(array, create_using=nx.DiGraph)
    if not nx.is_directed_acyclic_graph(graph):
        raise ValueError('Returned matrix contains a cycle.')
    if any(degree > 2 for _, degree in graph.in_degree()):
        raise ValueError('Returned matrix exceeds the two-parent limit.')
    return array.astype(int).tolist()


def export_matrices(output, matrices):
    """Retain trials in the log; deduplicate only the inference input."""
    raw = ''.join('Solution adjacency matrix:\n' +
                  ''.join(json.dumps(row) + '\n' for row in matrix) for matrix in matrices)
    (output / 'adjacency_matrix.txt').write_text(raw)
    unique = list(dict.fromkeys(json.dumps(matrix) for matrix in matrices))
    (output / 'unique_adjacency_matrix.txt').write_text(''.join(m + '\n' for m in unique))
    return len(unique)


def learn(args):
    from bnslqa.solvers import qaoa_solver
    from bnslqa.solvers.solver_utils import InvalidSampleError
    from quantum_testing.run_reports import failure_report

    if args.trials is None:
        args.trials = default_trials(args.dataset)
    if args.trials < 1:
        raise ValueError('Trials must be positive.')
    output = args.output_dir.resolve() / f'{args.dataset}_{time_ns()}'
    output.mkdir(parents=True)
    print(f'Testing run: {output}', flush=True)
    manifest = dict(schema_version=1, purpose='hardware testing only', status='preparing',
                    started_at_utc=datetime.now(timezone.utc).isoformat(),
                    backend='ibm', ibm_backend=args.ibm_backend or 'auto',
                    trials=args.trials, depth=args.depth, max_evaluations=args.maxiter,
                    shots=args.shots, final_shots=args.final_shots, seed=args.seed,
                    max_ibm_jobs=0 if args.dry_run else args.trials * (args.maxiter + 1),
                    trial_results=[])
    matrices = []
    token = ''
    try:
        manifest['data'] = prepare_dataset(args.dataset, output)
        manifest['source_sha256'] = {str(path.relative_to(ROOT)): digest(path) for path in [
            *sorted((ROOT / 'bnsl-qa/bnslqa').rglob('*.py')),
            ROOT / 'bnsl/datasets/grouping_nhanes.py', ROOT / 'bnsl/datasets/grouping_tpcds.py',
            ROOT / 'quantum_testing/workflow.py', ROOT / 'quantum_testing/run_reports.py']}
        manifest['status'] = 'planned' if args.dry_run else 'running'
        write_json(output / 'run.json', manifest)
        if not args.dry_run:
            if args.ibm_api_key_file:
                token = args.ibm_api_key_file.read_text().strip()
                if not token:
                    raise ValueError('IBM API key file is empty.')
            for trial in range(1, args.trials + 1):
                result_path = output / f'trial_{trial}.json'
                record = dict(trial=trial, seed=args.seed + trial - 1, file=result_path.name, status='running')
                manifest['trial_results'].append(record)
                write_json(output / 'run.json', manifest)
                print(f'IBM QPU trial {trial}/{args.trials}', flush=True)
                with (output / f'trial_{trial}.log').open('w') as log, redirect_stdout(log), redirect_stderr(log):
                    try:
                        qaoa_solver.main(SimpleNamespace(
                            dataset=str(output / 'solver_input.txt'), reps=args.depth, shots=args.shots,
                            final_shots=args.final_shots, maxiter=args.maxiter, seed=record['seed'],
                            qaoa_backend='ibm', ibm_backend=args.ibm_backend,
                            ibm_instance=args.ibm_instance,
                            ibm_api_key_file=str(args.ibm_api_key_file) if args.ibm_api_key_file else None,
                            qaoa_output=str(result_path), dry_run=False))
                    except InvalidSampleError:
                        # Preserve the rejected sample; never replace or repair it.
                        result = json.loads(result_path.read_text())
                        if result['status'] != 'no_valid_graph':
                            raise
                    else:
                        result = json.loads(result_path.read_text())
                record['status'] = result['status']
                if result['status'] == 'completed':
                    matrices.append(validate_matrix(result['adjacency_matrix'], len(manifest['data']['columns'])))
                manifest['unique_graphs'] = export_matrices(output, matrices)
                manifest['accepted_trials'] = len(matrices)
                write_json(output / 'run.json', manifest)
            manifest['status'] = ('completed' if len(matrices) == args.trials else
                                  'completed_with_rejections' if matrices else 'no_valid_graph')
    except (Exception, KeyboardInterrupt) as error:
        manifest.update(status='failed', error=str(error).replace(token, '[REDACTED]') if token else str(error))
        current = ((output, manifest) if manifest['trial_results'] and
                   manifest['trial_results'][-1]['status'] == 'running' else None)
        manifest['failure'] = failure_report(output, manifest, error, current=current, token=token,
            stage='execution' if manifest['trial_results'] else 'preparation')
    finally:
        # No credential file is copied. Redact possible provider error messages.
        if token:
            for pattern in ['*.log', 'trial_*.json']:
                for path in output.glob(pattern):
                    path.write_text(path.read_text().replace(token, '[REDACTED]'))
        manifest['unique_graphs'] = export_matrices(output, matrices)
        manifest['accepted_trials'] = len(matrices)
        manifest['matrix_sha256'] = digest(output / 'unique_adjacency_matrix.txt')
        manifest['trial_matrices_sha256'] = digest(output / 'adjacency_matrix.txt')
        manifest['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
        write_json(output / 'run.json', manifest)
        with ZipFile(output.with_suffix('.zip'), 'x', ZIP_DEFLATED) as bundle:
            for path in sorted(output.iterdir()):
                if path.is_file():
                    bundle.write(path, output.name + '/' + path.name)
        print(f"Status: {manifest['status']}\nReturn folder/ZIP: {output.with_suffix('.zip')}", flush=True)
        if manifest.get('error'):
            print(manifest['error'], file=sys.stderr)
        if 'data' in manifest:
            print(f"Logical qubits: {manifest['data']['qubits']}; maximum IBM jobs: {manifest['max_ibm_jobs']}")
    return 0 if manifest['status'] in ('planned', 'completed', 'completed_with_rejections') else 1


def evaluate(run, output_dir, allow_partial=False):
    """Reuse the production estimators, never a solver or quantum service."""
    import numpy as np
    import pandas as pd
    from pgmpy.inference import VariableElimination
    from bnsl.workloads import load_queries
    from scripts.summarize_results import modal_estimate

    manifest, matrices = load_returned_run(run, allow_partial=allow_partial)
    info = manifest['data']
    ce = estimator(info['family'])
    raw, encoded = ce.load_data(run / 'dataset.csv')
    if list(encoded.columns) != info['columns']:
        raise ValueError('Matrix column order does not match the estimator.')
    queries = load_queries(info['family'], raw, encoded, path=run / 'workload.csv')
    values = []
    # Finish validation before writing any inference output.
    for matrix in matrices:
        model = ce.fit_model(encoded, matrix)
        inference = VariableElimination(model)
        estimates = [float(ce.estimate_probability(inference, filters) * len(encoded)) for _, filters in queries]
        if not all(np.isfinite(value) and value >= 0 for value in estimates):
            raise ValueError('Inference returned invalid cardinalities.')
        values.append(estimates)
    suffix = 'partial_inference' if manifest['status']=='failed' else 'inference'
    output = output_dir.resolve() / f'{run.name}_{suffix}_{time_ns()}'
    output.mkdir(parents=True)
    if manifest['status']=='failed':
        (output/'PARTIAL.md').write_text(f"Partial results: {manifest['accepted_trials']} accepted trials out of {manifest['trials']} planned. The source experiment failed; only validated accepted graphs were evaluated.\n")
    merged = pd.DataFrame({'query_sql': [sql for sql, _ in queries]})
    for index, estimates in enumerate(values, 1):
        frame = pd.DataFrame({'query_sql': merged['query_sql'], 'estimated_cardinality': estimates})
        frame.to_csv(output / f'graph_{index}_cardinality.csv', index=False)
        merged[f'Graph_{index}.png'] = estimates
    merged.to_csv(output / 'final_queries_cardinality.csv', index=False)
    graph_columns = list(merged.columns[1:])
    stable = [modal_estimate(row, graph_columns) for _, row in merged.iterrows()]
    pd.DataFrame({'query_sql': merged['query_sql'], 'estimated_cardinality': stable}).to_csv(
        output / 'stable_cardinalities.csv', index=False)
    shutil.copyfile(run / 'unique_adjacency_matrix.txt', output / 'unique_adjacency_matrix.txt')
    write_json(output / 'inference.json', dict(source_run=str(run), dataset=info,
        source_status=manifest['status'], partial=manifest['status']=='failed',
        planned_trials=manifest['trials'], accepted_trials=manifest.get('accepted_trials'),
        unique_graphs=len(matrices), quantum_jobs=0))
    print(f'Cardinalities: {output / "final_queries_cardinality.csv"}')
    return 0


def load_returned_run(run, allow_partial=False):
    """Check artifact identity and graph validity before any import writes."""
    run = run.resolve()
    manifest = json.loads((run / 'run.json').read_text())
    partial = allow_partial and manifest['status']=='failed' and manifest.get('accepted_trials',0)>0
    if manifest['status'] not in ('completed', 'completed_with_rejections') and not partial:
        raise ValueError(f"Run is {manifest['status']}; only completed learning runs can be evaluated.")
    info = manifest['data']
    for name, expected in info['files_sha256'].items():
        if Path(name).name != name or digest(run / name) != expected:
            raise ValueError(f'Dataset/workload checksum mismatch: {name}')
    if digest(run / 'adjacency_matrix.txt') != manifest['trial_matrices_sha256']:
        raise ValueError('Returned trial matrices checksum mismatch.')
    if digest(run / 'unique_adjacency_matrix.txt') != manifest['matrix_sha256']:
        raise ValueError('Returned matrices checksum mismatch.')
    matrices = [validate_matrix(json.loads(line), len(info['columns'])) for line in
                (run / 'unique_adjacency_matrix.txt').read_text().splitlines() if line.strip()]
    if not matrices:
        raise ValueError('No accepted matrices to evaluate.')
    return manifest, matrices


def stage(run):
    """Make a verified return bundle selectable in the existing dispatch menu."""
    run = run.resolve()
    manifest, _ = load_returned_run(run)
    info = manifest['data']
    if digest(ROOT / f"workloads/{info['family']}.csv") != info['files_sha256']['workload.csv']:
        raise ValueError('Current pipeline workload differs; use evaluate with the saved workload instead.')
    folder = ROOT / 'bnsl-qa/dispatch_output/solver_outputs/QAOA' / (
        f"QAOA_Matrix_{info['csv_name']}_{manifest['trials']}_{manifest['shots']}_" +
        datetime.now().strftime('%Y-%m-%d_%H-%M-%S'))
    folder.mkdir(parents=True, exist_ok=False)
    for name in ['adjacency_matrix.txt', 'unique_adjacency_matrix.txt', 'dataset.csv', 'run.json']:
        shutil.copyfile(run / name, folder / name)
    print(f'Matrices staged: {folder}')
    print('Run bnsl-qa/dispatch.sh and select "Use previous unique matrices", then this folder.')
    print(f"Estimator: cardinality_estimation/cardinality_estimation_{CE_NAMES[info['family']]}.py")
    print(f'Use CE_DATASET_CSV={folder / "dataset.csv"} for the saved dataset.')
    return 0
