"""Evaluate returned hardware artifacts against existing frozen-input results.

This service never calls a structure-learning solver, IBM, or PostgreSQL.
The original result directories and returned artifacts remain unchanged.
"""
from contextlib import contextmanager
import html
import json
from pathlib import Path
import re
import shutil
import stat
import tempfile
from time import time_ns
import traceback
from zipfile import ZipFile

import numpy as np
import pandas as pd

from bnsl.workloads import normalize_query
from scripts import summarize_results as summaries
from quantum_testing.workflow import (
    ROOT, digest, evaluate_to_folder, load_returned_run, write_json,
)


@contextmanager
def returned_folder(source):
    """Open a returned folder or ZIP without extracting outside a temporary root."""
    source = Path(source).resolve()
    if source.is_dir():
        if any(path.is_symlink() for path in source.rglob('*')):
            raise ValueError('Returned session must not contain symbolic links.')
        yield source
        return
    with tempfile.TemporaryDirectory(prefix='qardinal-return-') as temporary:
        destination = Path(temporary)
        with ZipFile(source) as archive:
            targets = set()
            for member in archive.infolist():
                target = (destination / member.filename).resolve()
                if (Path(member.filename).is_absolute() or
                        destination not in target.parents or target in targets or
                        stat.S_ISLNK(member.external_attr >> 16)):
                    raise ValueError('Unsafe or duplicate path in returned ZIP.')
                targets.add(target)
            archive.extractall(destination)
        candidates = [destination] if (destination / 'session.json').is_file() else [
            p for p in destination.iterdir() if p.is_dir() and (p / 'session.json').is_file()]
        if len(candidates) != 1:
            raise ValueError('Return ZIP must contain exactly one session folder.')
        yield candidates[0]


def comparison_inputs(run, manifest, baseline_results):
    """Validate identity and load the existing comparison methods before inference."""
    info = manifest['data']
    dataset = info['experiment']
    if dataset not in summaries.TABLE_NUMBERS and dataset != 'tpcds_store_sales':
        raise ValueError(f'Unsupported comparison dataset: {dataset}')
    folder = baseline_results / dataset
    if (folder / '.running').exists():
        raise ValueError(f'{dataset}: comparison results are still running.')
    identity = folder / 'inputs.json'
    if not identity.is_file():
        raise ValueError(f'{dataset}: missing {identity}; supply completed SA/SQA results with frozen input manifests.')
    baseline = json.loads(identity.read_text())
    for key in ('experiment', 'family', 'columns', 'states', 'rows', 'files_sha256'):
        if not info.get(key) or info[key] != baseline['data'].get(key):
            raise ValueError(f'{dataset}: comparison input mismatch: {key}.')
    prepared = run / 'prepared_manifest.json'
    if not prepared.is_file() or not info.get('prepared_manifest_sha256'):
        raise ValueError(f'{dataset}: a frozen prepared input manifest is required.')
    saved = json.loads(prepared.read_text())
    sources = saved.get('encoding_sources_sha256', {})
    if sources != baseline.get('encoding_sources_sha256', {}):
        raise ValueError(f'{dataset}: comparison encoding definitions differ.')
    for name, expected in sources.items():
        path = (ROOT / name).resolve()
        if ROOT.resolve() not in path.parents or not path.is_file() or digest(path) != expected:
            raise ValueError(f'{dataset}: current encoding definition differs: {name}.')
    truth = summaries.load_truth(str(folder))
    if truth is None:
        raise ValueError(f'{dataset}: missing saved PostgreSQL/Chow–Liu measurements.')
    workload = pd.read_csv(run / 'workload.csv')
    ids = workload['query_id']
    if ids.isna().any() or ids.duplicated().any() or ids.str.strip().eq('').any():
        raise ValueError(f'{dataset}: missing or duplicate query IDs.')
    workload['join_key'] = workload['sql'].apply(normalize_query)
    truth = summaries.merge_estimates(workload, truth)
    config_file = ROOT / 'config' / f'{dataset}.env'
    cfg = summaries.parse_env(config_file)
    files = [identity, config_file, folder / 'chowliu_pg_final.csv', folder / 'configurations.csv']
    values, settings = {}, {}
    for solver in ('SA', 'SQA'):
        trials = cfg.get(f'{solver}_TRIALS', cfg.get('HEADLINE_TRIALS'))
        reads = cfg.get(f'{solver}_READS', cfg.get('HEADLINE_READS'))
        estimates = summaries.load_estimates(str(folder), solver, trials, reads)
        if estimates is None:
            raise ValueError(f'{dataset}: missing saved {solver} estimates for {trials} trials / {reads} reads.')
        raw_values = estimates[summaries.graph_columns(estimates)].to_numpy(dtype=float)
        if not np.isfinite(raw_values).all() or (raw_values < 0).any():
            raise ValueError(f'{dataset}: invalid {solver} cardinalities.')
        values[solver] = summaries.stable_estimates(truth, estimates)
        settings[solver] = dict(trials=int(trials), reads=int(reads))
        files.append(folder / 'estimates' / f'estimates_{solver}_T{trials}_R{reads}.csv')
    # Check truth and deterministic baseline cardinalities before writing any report.
    summaries.estimate_tables(truth, values['SA'], values['SQA'])
    provenance = dict(settings=settings, files_sha256={str(p): digest(p) for p in files})
    return truth, values, provenance


def evaluate_session(source, baseline_results, output_dir, allow_partial=False):
    """ZIP/folder -> production inference -> existing q-error/aggregation -> report."""
    source, baseline_results, output_dir = [Path(p).resolve() for p in (source, baseline_results, output_dir)]
    with returned_folder(source) as returned:
        if output_dir == returned.resolve() or returned.resolve() in output_dir.parents:
            raise ValueError('Output directory must be outside the returned session.')
        session = json.loads((returned / 'session.json').read_text())
        interrupted = session['status'] == 'running' and allow_partial
        if session['status'] not in ('completed', 'completed_with_rejections', 'failed', 'no_valid_graph') and not interrupted:
            raise ValueError('Session has not finished; use the returned execution results, not a preparation preview.')
        selected, records, names = [], [], set()
        for entry in session['experiments']:
            name = entry['folder']
            if not re.fullmatch(r'[0-9]+_[a-z0-9_]+', name) or name in names:
                raise ValueError('Invalid or duplicate session experiment folder.')
            names.add(name)
            run = returned / name
            if run.is_symlink() or returned.resolve() not in run.resolve().parents:
                raise ValueError('Invalid session experiment path.')
            manifest = json.loads((run / 'run.json').read_text())
            status = manifest['status']
            partial = status in ('failed', 'running') and allow_partial and manifest.get('accepted_trials', 0) > 0
            record = dict(experiment=name, dataset=manifest['data']['experiment'],
                          source_status=status, partial=partial,
                          planned_trials=manifest['trials'], accepted_trials=manifest.get('accepted_trials', 0))
            records.append(record)
            if status not in ('completed', 'completed_with_rejections') and not partial:
                record.update(status='skipped', reason=f'Learning status is {status}; no completed result to compare.')
                continue
            load_returned_run(run, allow_partial=allow_partial)
            truth, values, provenance = comparison_inputs(run, manifest, baseline_results)
            selected.append((name, manifest, truth, values, provenance, record))
        if not selected:
            raise ValueError('Session has no completed experiments with accepted graphs to evaluate.')

        # All returned inputs and comparison identities passed before any output writes.
        output = output_dir / f'{returned.name}_evaluation_{time_ns()}'
        output.mkdir(parents=True)
        report = dict(status='running', source=str(source), source_session_status=session['status'],
                      session_id=session.get('session_id'), baseline_results=str(baseline_results),
                      quantum_jobs=0, experiments=records,
                      partial=interrupted or any(r['partial'] for r in records),
                      source_archive_sha256=digest(source) if source.is_file() else None)
        write_json(output / 'evaluation.json', report)
        tables, statistics = [], []
        try:
            snapshot = output / 'returned_session'
            shutil.copytree(returned, snapshot, symlinks=False)
            for name, manifest, truth, values, provenance, record in selected:
                child = output / name
                child.mkdir()
                inferred = evaluate_to_folder(snapshot / name, child, allow_partial=allow_partial)
                estimates = pd.read_csv(inferred / 'final_queries_cardinality.csv')
                estimates['join_key'] = estimates['query_sql'].apply(normalize_query)
                qaoa = summaries.stable_estimates(truth, estimates)
                per_query, summary = summaries.estimate_tables(truth, values['SA'], values['SQA'], qaoa)
                per_query.to_csv(child / 'cardinality_estimates.csv', index=False)
                summary.to_csv(child / 'qerror_summary.csv', index=False)
                provenance.update(source_run_sha256=digest(snapshot / name / 'run.json'),
                    qaoa=dict(trials=manifest['trials'], accepted_trials=manifest['accepted_trials'],
                              depth=manifest['depth'], max_evaluations=manifest['max_evaluations'],
                              shots=manifest['shots'], final_shots=manifest['final_shots'], partial=record['partial']))
                write_json(child / 'comparison.json', provenance)
                record.update(status='compared', inference_folder=str(inferred.relative_to(output)))
                for frame, collection in ((per_query, tables), (summary, statistics)):
                    frame.insert(0, 'partial', record['partial'])
                    frame.insert(0, 'dataset', record['dataset'])
                    frame.insert(0, 'experiment', name)
                    collection.append(frame)
                write_json(output / 'evaluation.json', report)
            pd.concat(tables, ignore_index=True).to_csv(output / 'cardinality_estimates.csv', index=False)
            pd.concat(statistics, ignore_index=True).to_csv(output / 'qerror_summary.csv', index=False)
            report['status'] = ('completed_with_skips' if any(r['status'] == 'skipped' for r in records)
                                else 'completed_with_partial_results' if report['partial']
                                else 'completed')
            write_report(output, report, pd.concat(statistics, ignore_index=True))
        except (Exception, KeyboardInterrupt) as error:
            report.update(status='failed', error=str(error))
            (output / 'failure.log').write_text(traceback.format_exc())
            raise
        finally:
            write_json(output / 'evaluation.json', report)
        print(f'Local evaluation: {output / "index.html"}')
        return output


def write_report(output, report, summary):
    parts = ['<!doctype html><html lang="en"><meta charset="utf-8">',
             '<title>QAOA evaluation</title>',
             '<style>body{font-family:system-ui;margin:2rem;max-width:1400px}'
             'table{border-collapse:collapse}td,th{padding:.4rem;border:1px solid #ccc}'
             '.scroll{overflow-x:auto}</style>', '<h1>QAOA evaluation</h1>',
             f'<p>Evaluation: {html.escape(report["status"])}. '
             f'Hardware session {html.escape(str(report["session_id"] or "unknown"))}: '
             f'{html.escape(report["source_session_status"])}. '
             'No quantum jobs were submitted during evaluation.</p>',
             '<p>Existing stable aggregation across unique accepted graphs; '
             'q-error clamps estimated and actual counts to at least 1.</p>',
             '<h2>Q-error comparison</h2><div class="scroll">', summary.to_html(index=False), '</div>',
             '<p><a href="qerror_summary.csv">Summary CSV</a> · '
             '<a href="cardinality_estimates.csv">All query estimates and q-errors</a> · '
             '<a href="evaluation.json">Provenance and statuses</a></p>', '<h2>Experiments</h2>']
    for record in report['experiments']:
        name = html.escape(record['experiment'])
        parts.append(f'<h3>{name}</h3>')
        parts.append(f'<p>Learning: {html.escape(record["source_status"])}; '
                     f'accepted trials: {record["accepted_trials"]}/{record["planned_trials"]}; '
                     f'partial: {record["partial"]}.</p>')
        if record['status'] == 'skipped':
            parts.append(f'<p>Skipped: {html.escape(record["reason"])}</p>')
        else:
            parts.append(f'<p><a href="{name}/cardinality_estimates.csv">Query comparison</a> · '
                         f'<a href="{name}/qerror_summary.csv">Q-error summary</a> · '
                         f'<a href="{name}/comparison.json">Settings and input hashes</a></p>')
    parts.append('</html>')
    (output / 'index.html').write_text('\n'.join(parts))
