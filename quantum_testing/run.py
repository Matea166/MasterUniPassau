"""CLI for optional, isolated IBM learning tests and returned-matrix inference."""
import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from quantum_testing.workflow import EXPERIMENTS, ROOT, evaluate, learn, stage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('learn', help='Dataset -> real IBM QPU learning -> adjacency matrices')
    run.add_argument('--dataset', choices=EXPERIMENTS, required=True)
    run.add_argument('--trials', type=int, help='Override the existing dataset trial count for this run')
    run.add_argument('--depth', type=int, default=1, help='QAOA layers p')
    run.add_argument('--maxiter', type=int, default=30, help='Maximum objective evaluations per trial')
    run.add_argument('--shots', type=int, default=1024)
    run.add_argument('--final-shots', type=int, default=1024)
    run.add_argument('--seed', type=int, default=42)
    run.add_argument('--ibm-backend', default=os.environ.get('IBM_BACKEND') or None)
    run.add_argument('--ibm-instance', default=os.environ.get('IBM_INSTANCE') or None)
    secret = Path('/run/secrets/ibm_api_key')
    run.add_argument('--ibm-api-key-file', type=Path, default=secret if secret.is_file() else None)
    run.add_argument('--dry-run', action='store_true', help='Prepare data and export plan without authentication or submission')
    run.add_argument('--output-dir', type=Path, default=ROOT / 'results/quantum_testing')
    session = commands.add_parser('session', help='Run a whole experiment plan in one shared IBM session')
    source = session.add_mutually_exclusive_group(required=True)
    source.add_argument('--plan', type=Path, help='JSON experiment list to prepare before session creation')
    source.add_argument('--prepared', type=Path, help='Previously prepared session folder')
    session.add_argument('--max-time', type=int, default=28800, help='Requested maximum session duration in seconds (default: 28800, 8 hours)')
    session.add_argument('--ibm-backend', default=os.environ.get('IBM_BACKEND') or None)
    session.add_argument('--ibm-instance', default=os.environ.get('IBM_INSTANCE') or None)
    session.add_argument('--ibm-api-key-file', type=Path, default=secret if secret.is_file() else None)
    session.add_argument('--output-dir', type=Path, default=ROOT / 'results/quantum_testing')
    session.add_argument('--dry-run', action='store_true', help='Prepare all datasets/QUBOs without IBM access')
    infer = commands.add_parser('evaluate', help='Returned run folder -> existing cardinality estimators; no quantum jobs')
    infer.add_argument('--run', type=Path, required=True, help='Extracted run folder containing run.json')
    infer.add_argument('--allow-partial', action='store_true', help='Evaluate saved accepted graphs from a failed or interrupted run; label output as partial')
    infer.add_argument('--output-dir', type=Path, default=ROOT / 'results/quantum_testing')
    compare = commands.add_parser('evaluate-session', help='Returned session ZIP/folder -> cardinalities, q-errors and comparison report')
    compare.add_argument('--run', type=Path, required=True, help='Returned session ZIP or extracted session folder')
    compare.add_argument('--baseline-results', type=Path, default=ROOT / 'results', help='Existing SA/SQA and PostgreSQL/Chow–Liu result directories')
    compare.add_argument('--output-dir', type=Path, default=ROOT / 'results/quantum_testing')
    compare.add_argument('--allow-partial', action='store_true', help='Include saved accepted trials from failed or interrupted experiments, labelled partial')
    install = commands.add_parser('stage', help='Import a returned run into the existing previous-matrices menu')
    install.add_argument('--run', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'evaluate-session':
        from quantum_testing.evaluation import evaluate_session
        evaluate_session(args.run, args.baseline_results, args.output_dir, allow_partial=args.allow_partial)
        return 0
    if args.command == 'session':
        if args.max_time < 1:
            parser.error('Session max-time must be positive.')
        from quantum_testing.session_workflow import run_session
        return run_session(args)
    if args.command == 'learn':
        if min(args.trials if args.trials is not None else 1, args.depth, args.shots, args.final_shots) < 1:
            parser.error('Trials, depth and shots must be positive.')
        if args.maxiter < 2 * args.depth + 2:
            parser.error('COBYLA requires maxiter >= 2 * depth + 2.')
        return learn(args)
    if args.command == 'stage':
        return stage(args.run)
    return evaluate(args.run, args.output_dir, allow_partial=args.allow_partial)


if __name__ == '__main__':
    sys.exit(main())
