#!/usr/bin/env python3
"""Build cache-only provider-aware advanced statistics and provenance products."""
from __future__ import annotations

import argparse,json,sys
from datetime import datetime,timezone
from pathlib import Path
import pandas as pd

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from analytics.provider_aware import build_player_match,build_player_season,build_team_match,build_team_season
from integrations.whoscored.workflows import atomic_csv,atomic_json


def read(path:Path)->pd.DataFrame:return pd.read_csv(path,low_memory=False) if path.exists() else pd.DataFrame()


def build(season:str="2627")->dict:
    model=ROOT/f"data/models/season_{season}";quality=ROOT/f"data/quality/season_{season}"
    player_match=build_player_match(read(model/f"understat_player_match_{season}.csv"),read(model/f"bzzoiro_player_match_{season}.csv"),read(model/f"bzzoiro_shot_event_{season}.csv"),read(model/f"current_player_match_log_{season}.csv"))
    player_provider,player_season=build_player_season(player_match)
    team_match=build_team_match(read(model/f"understat_team_match_{season}.csv"),read(model/f"bzzoiro_team_match_{season}.csv"))
    team_provider,team_season=build_team_season(team_match)
    outputs={
        model/f"provider_player_match_{season}.csv":player_match,
        model/f"provider_player_season_{season}.csv":player_season,
        model/f"provider_player_season_by_source_{season}.csv":player_provider,
        model/f"provider_team_match_{season}.csv":team_match,
        model/f"provider_team_season_{season}.csv":team_season,
        model/f"provider_team_season_by_source_{season}.csv":team_provider,
    }
    overlap=[]
    for level,frame,metrics in (("player",player_match,("xg","xa","shots","key_passes")),("team",team_match,("xg","xga"))):
        for metric in metrics:
            left=pd.to_numeric(frame.get(f"understat_{metric}"),errors="coerce");right=pd.to_numeric(frame.get(f"bzzoiro_{metric}"),errors="coerce");both=left.notna()&right.notna();delta=(left[both]-right[both]).abs()
            overlap.append({"level":level,"metric":metric,"overlap_observations":int(both.sum()),"mean_absolute_delta":delta.mean(),"max_absolute_delta":delta.max(),"comparison":"descriptive_only_models_are_not_interchangeable"})
    overlap=pd.DataFrame(overlap);outputs[quality/f"provider_overlap_validation_{season}.csv"]=overlap
    for path,frame in outputs.items():atomic_csv(frame,path)
    canonical_players=int(player_match.canonical_player_id.nunique())
    fantrax_mapped_players=int(player_match.get("fantrax_player_id",pd.Series(dtype=object)).dropna().astype(str).nunique())
    report={"status":"PASS","season":season,"built_at":datetime.now(timezone.utc).isoformat(),
            "player_match_rows":len(player_match),
            "provider_observed_canonical_players":canonical_players,
            "fantrax_mapped_provider_players":fantrax_mapped_players,
            "team_match_rows":len(team_match),"team_matches":int(team_match.canonical_match_id.nunique()),
            "player_selected_coverage":{m:int(player_match[f"selected_{m}"].notna().sum()) for m in ("xg","xa","xgot","shots","shots_on_target")},
            "team_selected_coverage":{m:int(team_match[f"selected_{m}"].notna().sum()) for m in ("xg","xga","xgot","shots","shots_on_target")},
            "understat_team_matches":int(team_match.understat_xg.notna().sum()/2),"bzzoiro_team_matches":int(team_match.bzzoiro_xg.notna().sum()/2),
            "team_selected_reciprocal":bool(all(len(g)==2 and abs(float(g.selected_xg.iloc[0])-float(g.selected_xga.iloc[1]))<1e-9 and abs(float(g.selected_xg.iloc[1])-float(g.selected_xga.iloc[0]))<1e-9 for _,g in team_match.groupby("canonical_match_id"))),
            "selection_policy":"match metrics prefer Understat then Bzzoiro; season metrics use one explicitly named provider per metric"}
    atomic_json(report,quality/f"provider_aware_advanced_{season}.json");print(json.dumps(report,indent=2));return report


if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--season",default="2627");args=parser.parse_args();build(args.season)
