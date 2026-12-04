"""CLI for optional, isolated IBM learning tests and returned-matrix inference."""
import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from workflow import EXPERIMENTS, ROOT, evaluate, learn, stage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('learn', help='Dataset -> real IBM QPU learning -> adjacency matrices')
    run.add_argument('--dataset', choices=EXPERIMENTS, required=True)
    run.add_argument('--trials', type=int, default=1)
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
    infer = commands.add_parser('evaluate', help='Returned run folder -> existing cardinality estimators; no quantum jobs')
    infer.add_argument('--run', type=Path, required=True, help='Extracted run folder containing run.json')
    infer.add_argument('--output-dir', type=Path, default=ROOT / 'results/quantum_testing')
    install = commands.add_parser('stage', help='Import a returned run into the existing previous-matrices menu')
    install.add_argument('--run', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'learn':
        if min(args.trials, args.depth, args.shots, args.final_shots) < 1:
            parser.error('Trials, depth and shots must be positive.')
        if args.maxiter < 2 * args.depth + 2:
            parser.error('COBYLA requires maxiter >= 2 * depth + 2.')
        return learn(args)
    if args.command == 'stage':
        return stage(args.run)
    return evaluate(args.run, args.output_dir)


if __name__ == '__main__':
    sys.exit(main())
