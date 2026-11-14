"""Repair acquisition bookkeeping from validated local payloads. No provider calls."""
import argparse
import json
import sys
from pathlib import Path
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from integrations.whoscored.cache_reconciliation import reconcile_cache_manifest
from integrations.whoscored.workflows import atomic_csv


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--season',choices=['2627'],default='2627')
    parser.add_argument('--apply',action='store_true');args=parser.parse_args()
    path=ROOT/f'data/reference/whoscored_season_manifest_{args.season}.csv'
    fixtures=pd.read_csv(ROOT/f'data/models/season_{args.season}/team_matches_{args.season}.csv')
    manifest=pd.read_csv(path)
    repaired=reconcile_cache_manifest(manifest,ROOT/f'data/raw/whoscored/{args.season}/poc',fixtures=fixtures)
    if args.apply:
        from core.services.machine_role import require_commissioner_writer
        require_commissioner_writer('cache-only WhoScored manifest reconciliation')
        atomic_csv(repaired,path)
    print(json.dumps({'mode':'APPLY' if args.apply else 'PREVIEW','states':repaired.planner_status.value_counts().to_dict()},indent=2))
    return 0


if __name__=='__main__':raise SystemExit(main())
