"""Local logs and summaries for learning sessions; no external notifications."""
from datetime import datetime, timezone
import json
from pathlib import Path
import traceback

from quantum_testing.workflow import write_json


def event(output, name, **details):
    with (output / 'events.jsonl').open('a') as handle:
        record = dict(timestamp_utc=datetime.now(timezone.utc).isoformat(), event=name)
        record.update(details)
        handle.write(json.dumps(record) + '\n')
        handle.flush()


def failure_report(output, plan, error, current=None, token='', stage='execution'):
    clean = lambda text: text.replace(token, '[REDACTED]') if token else text
    report = dict(timestamp_utc=datetime.now(timezone.utc).isoformat(), stage=stage,
                  error_type=type(error).__name__, message=clean(str(error)),
                  session_id=plan.get('session_id'), experiment=None, trial=None,
                  job_id=None, phase=None, evaluation=None,
                  traceback=clean(''.join(traceback.format_exception(type(error), error, error.__traceback__))))
    manifest = None
    record = None
    result = None
    if current:
        folder, manifest = current
        report['experiment'] = folder.name
        if manifest.get('trial_results'):
            record = manifest['trial_results'][-1]
            report['trial'] = record['trial']
            path = folder / record['file']
            if path.is_file():
                result = json.loads(path.read_text())
                latest = (result.get('jobs') or [{}])[-1]
                for field in ['job_id', 'phase', 'evaluation']:
                    report[field] = latest.get(field)
    write_json(output / 'failure.json', report)
    (output / 'failure.log').write_text(report['traceback'])
    event(output, 'failure', **{k:v for k,v in report.items() if k != 'traceback'})
    if current:
        folder, manifest = current
        manifest.update(status='failed', failure=report)
        if record:
            record.update(status='failed', error=report['message'], job_id=report['job_id'])
        if result is not None:
            # A retrieval error does not establish that the remote job itself failed.
            result.update(status='failed', failure=report)
            if result.get('jobs') and result['jobs'][-1].get('status') == 'submitted':
                result['jobs'][-1]['result_status'] = 'unavailable'
            write_json(folder / record['file'], result)
        write_json(folder / 'run.json', manifest)
    return report


def summary(output, plan):
    lines = ['# Quantum learning run', '', f"Status: **{plan['status']}**", '',
             f"Session: `{plan.get('session_id') or 'not opened'}`", '',
             '| Experiment | Planned trials | Accepted | Rejected | Failed | Not started | Status |',
             '|---|---:|---:|---:|---:|---:|---|']
    rows=[]
    for entry in plan['experiments']:
        manifest=json.loads((output/entry['folder']/'run.json').read_text())
        records=manifest['trial_results']
        row=dict(experiment=entry['folder'], planned_trials=manifest['trials'],
                 accepted=manifest.get('accepted_trials',0),
                 rejected=sum(r['status']=='no_valid_graph' for r in records),
                 failed=sum(r['status']=='failed' for r in records),
                 not_started=manifest['trials']-len(records), status=manifest['status'])
        rows.append(row)
        lines.append('| {experiment} | {planned_trials} | {accepted} | {rejected} | {failed} | {not_started} | {status} |'.format(**row))
    if (output/'failure.json').is_file():
        failure=json.loads((output/'failure.json').read_text())
        lines += ['', '## Failure', '', failure['message'], '',
                  f"Experiment: `{failure['experiment']}`; trial: `{failure['trial']}`; job: `{failure['job_id']}`.",
                  '', 'Details and traceback: `failure.json` and `failure.log`.']
    if plan.get('close_error'):
        lines += ['', 'Session close error: ' + plan['close_error']]
    lines += ['', '## Cardinality-estimation inputs', '',
              'Each experiment folder retains its accepted adjacency matrices, raw dataset, encoded solver input,',
              'encoding mappings, workload, checksums, settings, job results and logs. Completed experiments can',
              'be evaluated directly. For a failed experiment with accepted trials, `evaluate --allow-partial`',
              'explicitly evaluates only those accepted graphs and labels the inference as partial.', '',
              'Rejected and failed trials never contribute a graph. A result-retrieval error may leave a remote',
              'job running or completed: inspect its saved IBM job ID before any manual resubmission.', '']
    (output/'SUMMARY.md').write_text('\n'.join(lines))
    write_json(output/'summary.json',dict(status=plan['status'],session_id=plan.get('session_id'),experiments=rows))
