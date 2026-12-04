"""Prepare/reuse frozen inputs without a database or any solver execution."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'bnsl-qa')]

from bnsl.datasets.prepared import EXPERIMENTS, install_dataset, prepared_dataset


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--all', action='store_true')
    source.add_argument('--dataset', choices=EXPERIMENTS)
    parser.add_argument('--install', action='store_true', help='Copy verified CSV/TXT into the regular pipeline paths')
    parser.add_argument('--manifest', type=Path, help='Save input provenance for one installed dataset')
    parser.add_argument('--regenerate', action='store_true', help='Explicitly rebuild the selected bundle after reviewing input changes')
    args = parser.parse_args()
    if args.manifest and (args.all or not args.install):
        parser.error('--manifest requires --dataset and --install.')
    for experiment in EXPERIMENTS if args.all else [args.dataset]:
        if args.install:
            install_dataset(experiment, regenerate=args.regenerate, manifest_path=args.manifest)
        else:
            with prepared_dataset(experiment, regenerate=args.regenerate) as (folder, _):
                print(f'Verified inputs: {folder}')


if __name__ == '__main__':
    main()
