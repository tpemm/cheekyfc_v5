#!/usr/bin/env python3
"""Build season-scoped Understat player/team match facts from the raw cache."""
from __future__ import annotations
import json,sys
from datetime import datetime,timezone
from pathlib import Path
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from fantrax.live.understat_live import build_understat_match_products
from integrations.whoscored.workflows import atomic_csv,atomic_json

def player_assignment_gates(players:pd.DataFrame)->pd.DataFrame:
    keys=["canonical_match_id","fantrax_player_id"]
    valid=players[keys].apply(lambda s:s.astype("string").str.strip().ne("").fillna(False))
    counts={
        "player_missing_match":int((~valid.canonical_match_id).sum()),
        "player_missing_period":int(pd.to_numeric(players.period,errors="coerce").isna().sum()),
        "match_team_mismatch":players.attrs["assignment_quality"]["match_team_mismatch"],
        "duplicate_resolved_player_match":int(players.loc[valid.all(axis=1)].duplicated(keys,keep=False).sum()),
    }
    return pd.DataFrame([{"gate":key,"passed":count==0,"observed":str(count)} for key,count in counts.items()])

def main()->int:
    season="2627";raw=ROOT/f"data/raw/understat/{season}";model=ROOT/f"data/models/season_{season}";quality=ROOT/f"data/quality/season_{season}";reference=ROOT/"data/reference"
    schedule_path=raw/f"understat_schedule_{season}_ENG-Premier_League.csv";player_path=raw/f"understat_player_match_stats_{season}_ENG-Premier_League.csv"
    required=[schedule_path,player_path,model/f"premier_league_clubs_{season}.csv",model/f"team_matches_{season}.csv",reference/f"player_registry_{season}.csv"]
    missing=[str(p.relative_to(ROOT)) for p in required if not p.exists()]
    if missing: print(json.dumps({"status":"BLOCKED","missing":missing},indent=2));return 2
    retrieved=datetime.fromtimestamp(max(schedule_path.stat().st_mtime,player_path.stat().st_mtime),timezone.utc).isoformat()
    from analytics.teams.schedule_sync import read_sync_guard
    from fantrax.live.understat_live import _team_key
    safe=read_sync_guard(ROOT,season,allow_partial=True)
    inputs=[pd.read_csv(p) for p in required]
    blocked=inputs[3].loc[~inputs[3].match_id.isin(safe.match_id)]
    blocked_pairs={(_team_key(r.home_club_id),_team_key(r.away_club_id)) for r in blocked.itertuples()}
    quarantined=inputs[0].apply(lambda r:(_team_key(r.home_team),_team_key(r.away_team)) in blocked_pairs,axis=1)
    excluded=set(inputs[0].loc[quarantined,'game_id'])
    inputs[0]=inputs[0].loc[~quarantined].copy()
    inputs[1]=inputs[1].loc[~inputs[1].game_id.isin(excluded)].copy()
    inputs[3]=safe
    identity,players,teams,unresolved=build_understat_match_products(*inputs,retrieved_at=retrieved,season_id=season)
    reciprocal=all(len(g)==2 and abs(float(g.xg.iloc[0])-float(g.xga.iloc[1]))<1e-9 and abs(float(g.xga.iloc[0])-float(g.xg.iloc[1]))<1e-9 for _,g in teams.groupby("canonical_match_id"))
    expected_matches=len(identity);expected_team_rows=expected_matches*2
    exact_statuses={"RESOLVED_EXACT","RESOLVED_EXACT_PAIR"};exact_identity=identity.resolution_status.isin(exact_statuses)
    gates=pd.DataFrame([
        {"gate":"exact_match_identity","passed":expected_matches>0 and exact_identity.all(),"observed":f"{exact_identity.sum()}/{expected_matches}"},
        {"gate":"team_perspectives","passed":len(teams)==expected_team_rows and teams.canonical_club_id.nunique()==20,"observed":f"{len(teams)} rows / {teams.canonical_club_id.nunique()} clubs"},
        {"gate":"xg_xga_reciprocity","passed":reciprocal,"observed":str(reciprocal)},
        {"gate":"player_match_rows","passed":len(players)>0,"observed":str(len(players))},
        {"gate":"played_zero_preserved","passed":bool(((players.minutes>0)&players.xg.eq(0)).any()),"observed":str(int(((players.minutes>0)&players.xg.eq(0)).sum()))},
    ])
    gates=pd.concat([gates,player_assignment_gates(players)],ignore_index=True)
    atomic_csv(identity,reference/f"understat_match_identity_{season}.csv");atomic_csv(players,model/f"understat_player_match_{season}.csv");atomic_csv(teams,model/f"understat_team_match_{season}.csv");atomic_csv(unresolved,quality/f"understat_unresolved_players_{season}.csv");atomic_csv(gates,quality/f"understat_gw1_quality_gates_{season}.csv")
    report={"status":"CURRENT" if gates.passed.all() else "FAILED_QUALITY_GATES","matches":len(identity),"team_rows":len(teams),"player_rows":len(players),"mapped_players":int(players.canonical_player_id.notna().sum()),"unresolved_players":len(unresolved),"retrieved_at":retrieved,"built_at":datetime.now(timezone.utc).isoformat()}
    from scripts.refresh_understat_live import refresh_plan
    coverage=refresh_plan(season)
    report.update(integrity_status='PASS' if gates.passed.all() else 'FAIL',
                  quarantined_understat_match_ids=sorted(excluded),
                  coverage_status='PARTIAL' if coverage['missing_matches'] else 'PASS',
                  expected_completed_matches=coverage['expected_completed_matches'],
                  missing_matches=coverage['missing_matches'])
    atomic_json(report,quality/f"understat_live_latest_{season}.json");print(json.dumps(report,indent=2));return 0 if gates.passed.all() else 2
if __name__=="__main__":raise SystemExit(main())
