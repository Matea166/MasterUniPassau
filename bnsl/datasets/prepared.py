"""Shared, persistent dataset inputs for annealing, QAOA and inference."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]

EXPERIMENTS = {
    'wetgrass_100': ('wetgrass', 'WetGrass_variance_zero', 100),
    'wetgrass_10000': ('wetgrass', 'WetGrass_10000', 10000),
    'market_basket_100': ('market_basket', 'DataMining_MarketBasket_100', 100),
    'market_basket_10000': ('market_basket', 'DataMining_MarketBasket_10000', 10000),
    'nhanes': ('nhanes', 'NHANES_age_prediction', None),
    'tpcds_store_sales': ('tpcds_store_sales', 'TPCDS_store_sales_10000', None),
}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, data):
    Path(path).write_text(json.dumps(data, indent=2) + '\n')


def _create_dataset(experiment, output, reuse_existing=True):
    """Prepare once using the existing repository generators and converters."""
    import pandas as pd
    from bnslqa.solvers.solver_utils import getData

    family, csv_name, size = EXPERIMENTS[experiment]
    config = dataset_config(experiment)
    existing_csv = ROOT / 'bnsl/datasets/data' / (csv_name + '.csv')
    existing_txt = ROOT / 'bnsl-qa' / config['SOLVER_TXT']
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
            if reuse_existing and existing_txt.is_file():
                shutil.copyfile(existing_txt, txt_path)
            else:
                command(['-m', 'bnslqa', 'generate', str(ROOT / 'bnsl-qa/problems/WetGrass.json'),
                         '--size', str(size), '--expected', '--name', solver_name])
                shutil.move(output / f'qa-datasets/{solver_name}.txt', txt_path)
            (output / 'qa-datasets').rmdir()
            command([str(ROOT / 'bnsl/datasets/txt_to_csv_wetgrass.py')],
                    INPUT_TXT_FILE=str(txt_path), OUTPUT_CSV_FILE=str(csv_path))
            columns = ['cloud', 'sprinkler', 'rain', 'wetgrass']
        else:
            if family == 'market_basket':
                if reuse_existing and existing_csv.is_file():
                    shutil.copyfile(existing_csv, csv_path)
                else:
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
                    command([str(ROOT / 'bnsl/datasets/gen_sample_csv_tpcds.py'), '--check',
                             '--output', str(csv_path)])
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
    if len(examples) != (size or int(config.get('GEN_SIZE', 10000))):
        raise ValueError(f'{experiment}: unexpected dataset row count.')
    if existing_csv.is_file() and (reuse_existing or size is None):
        pd.testing.assert_frame_equal(pd.read_csv(existing_csv), pd.read_csv(csv_path))
    if reuse_existing and existing_txt.is_file():
        prior_examples, prior_n, prior_states, _, _ = getData(str(existing_txt))
        if (examples, n, states) != (prior_examples, prior_n, prior_states):
            raise ValueError(f'{experiment}: existing CSV and solver TXT disagree; resolve them before preparing.')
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


FILES = ('dataset.csv', 'solver_input.txt', 'workload.csv', 'encoding.json')


def dataset_config(experiment):
    settings = {}
    for line in (ROOT / 'config' / f'{experiment}.env').read_text().splitlines():
        key, separator, value = line.partition('=')
        if separator:
            settings[key.strip()] = value.split('#', 1)[0].strip().strip('"').strip("'")
    return settings


def cache_directory():
    return Path(os.environ.get('PREPARED_DATASETS_DIR', ROOT / 'datasets/prepared')).resolve()


def encoding_sources(family):
    if family == 'nhanes':
        paths = [ROOT / 'bnsl/datasets/grouping_nhanes.py']
    elif family == 'tpcds_store_sales':
        paths = [ROOT / 'bnsl/datasets/grouping_tpcds.py']
    elif family == 'wetgrass':
        paths = [ROOT / 'bnsl-qa/problems/WetGrass.json']
    else:
        paths = []
    return {str(path.relative_to(ROOT)): digest(path) for path in paths}


def _verify(folder, experiment):
    manifest = json.loads((folder / 'manifest.json').read_text())
    info = manifest['data']
    if manifest['schema_version'] != 1 or info['experiment'] != experiment:
        raise ValueError(f'{experiment}: prepared dataset identity mismatch.')
    if set(info['files_sha256']) != set(FILES):
        raise ValueError(f'{experiment}: incomplete prepared dataset manifest.')
    for name in FILES:
        if digest(folder / name) != info['files_sha256'][name]:
            raise ValueError(f'{experiment}: checksum mismatch for {name}; prepared data was not regenerated.')
    family = EXPERIMENTS[experiment][0]
    if manifest['encoding_sources_sha256'] != encoding_sources(family):
        raise ValueError(f'{experiment}: encoding code differs from the frozen dataset; review before regeneration.')
    if digest(ROOT / f'workloads/{family}.csv') != info['files_sha256']['workload.csv']:
        raise ValueError(f'{experiment}: workload differs from the frozen dataset; review before regeneration.')
    return info


@contextmanager
def prepared_dataset(experiment, regenerate=False):
    """Publish a complete bundle once; serialize readers and writers per dataset."""
    if experiment not in EXPERIMENTS:
        raise ValueError(f'Unknown dataset: {experiment}')
    cache = cache_directory()
    cache.mkdir(parents=True, exist_ok=True)
    folder = cache / experiment
    # Kernel releases the lock if preparation is interrupted. Docker runs Linux.
    with (cache / f'.{experiment}.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not folder.exists() or regenerate:
            with tempfile.TemporaryDirectory(prefix=f'.{experiment}_', dir=cache) as staging:
                fresh = Path(staging) / 'new'
                fresh.mkdir()
                info = _create_dataset(experiment, fresh, reuse_existing=not regenerate)
                manifest = dict(schema_version=1, created_at_utc=datetime.now(timezone.utc).isoformat(),
                                encoding_sources_sha256=encoding_sources(info['family']), data=info)
                write_json(fresh / 'manifest.json', manifest)
                _verify(fresh, experiment)
                previous = Path(staging) / 'previous'
                if folder.exists():
                    folder.rename(previous)
                try:
                    fresh.rename(folder)
                except BaseException:
                    if previous.exists():
                        previous.rename(folder)
                    raise
                print(f'Prepared inputs: {folder}', flush=True)
        info = _verify(folder, experiment)
        yield folder, info


def snapshot_dataset(experiment, output):
    """Copy the same verified input bytes into a hardware run's return bundle."""
    with prepared_dataset(experiment) as (folder, info):
        for name in (*FILES, 'preparation.log', 'manifest.json'):
            target = 'prepared_manifest.json' if name == 'manifest.json' else name
            shutil.copyfile(folder / name, output / target)
        return dict(info, prepared_manifest_sha256=digest(folder / 'manifest.json'))


def install_dataset(experiment, regenerate=False, manifest_path=None):
    """Stage frozen bytes at the existing annealing/CE/database input paths."""
    with prepared_dataset(experiment, regenerate=regenerate) as (folder, info):
        config = dataset_config(experiment)
        destinations = {
            'dataset.csv': ROOT / 'bnsl/datasets/data' / (info['csv_name'] + '.csv'),
            'solver_input.txt': ROOT / 'bnsl-qa' / config['SOLVER_TXT'],
        }
        for name, destination in destinations.items():
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.is_file() or digest(destination) != info['files_sha256'][name]:
                shutil.copyfile(folder / name, destination)
        if manifest_path is not None:
            manifest_path = Path(manifest_path)
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(folder / 'manifest.json', manifest_path)
        print(f'Reusing verified inputs: {experiment}', flush=True)
