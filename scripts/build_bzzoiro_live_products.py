#!/usr/bin/env python3
"""Normalize cached Bzzoiro facts without changing other provider products."""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def norm(value):
    value = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[^a-z0-9]", "", value.replace("football club", "").replace(" fc", "").replace(" city", ""))


def state(row, key):
    if key not in row or row[key] is None: return "MISSING"
    return "REPORTED_ZERO" if row[key] == 0 else "REPORTED_VALUE"


def frame(rows, columns): return pd.DataFrame(rows).reindex(columns=columns)


def build(season="2627"):
    raw = ROOT / f"data/raw/bzzoiro/{season}"
    model = ROOT / f"data/models/season_{season}"
    quality = ROOT / f"data/quality/season_{season}"
    reference = ROOT / "data/reference"
    events_doc = json.loads((raw / "events.json").read_text(encoding="utf-8"))
    fixtures = pd.read_csv(model / f"team_matches_{season}.csv")
    ws = pd.read_csv(model / f"advanced/whoscored_lineup_{season}.csv")
    events, team_xwalk, event_xwalk, quarantined = events_doc["results"], [], [], []
    mapped = {}
    for event in events:
        candidates = fixtures[(fixtures.home_club.map(norm) == norm(event["home_team"])) &
                              (fixtures.away_club.map(norm) == norm(event["away_team"])) &
                              (pd.to_numeric(fixtures["round"], errors="coerce") == event.get("round_number"))].copy()
        candidates["delta"] = (pd.to_datetime(candidates.kickoff_time, utc=True) - pd.Timestamp(event["event_date"])).abs().dt.total_seconds()
        candidates = candidates[candidates.delta <= 48 * 3600]
        if len(candidates) != 1:
            quarantined.append({"record_type": "event", "provider_id": event["id"], "reason": f"{len(candidates)} canonical candidates"}); continue
        match = candidates.iloc[0]; mapped[event["id"]] = match
        event_xwalk.append({"bzzoiro_event_id": event["id"], "canonical_match_id": match.canonical_match_id,
                            "mapping_method": "home_away_round_kickoff", "kickoff_delta_seconds": int(match.delta)})
        for side in ("home", "away"):
            team_xwalk.append({"bzzoiro_team_id": event[f"{side}_team_id"], "bzzoiro_team_name": event[f"{side}_team"],
                               "club_id": match[f"{side}_club_id"], "mapping_method": "fixture_identity"})
    team_xwalk = pd.DataFrame(team_xwalk).drop_duplicates()
    conflicts = team_xwalk.groupby("bzzoiro_team_id").club_id.nunique() if len(team_xwalk) else pd.Series(dtype=int)
    bad_teams = set(conflicts[conflicts > 1].index)

    player_evidence = []
    for event in events:
        if event["id"] not in mapped: continue
        path = raw / "events" / str(event["id"]) / "lineups.json"
        if not path.exists(): continue
        lineup = json.loads(path.read_text(encoding="utf-8")); match = mapped[event["id"]]
        for side in ("home", "away"):
            block = lineup.get("lineups", {}).get(side, {})
            for status_key, started in (("players", True), ("substitutes", False)):
                for player in block.get(status_key, []) or []:
                    candidates = ws[(ws.canonical_match_id == match.canonical_match_id) &
                                    (ws.club_id == match[f"{side}_club_id"]) &
                                    (ws.whoscored_player_name.map(norm) == norm(player.get("name")))]
                    canonical = candidates.canonical_player_id.dropna().unique()
                    player_evidence.append({"bzzoiro_player_id": player["id"], "bzzoiro_player_name": player.get("name"),
                        "canonical_player_id": canonical[0] if len(canonical) == 1 else pd.NA,
                        "club_id": match[f"{side}_club_id"], "canonical_match_id": match.canonical_match_id,
                        "lineup_status": "STARTER" if started else "BENCH", "identity_status": "MAPPED" if len(canonical) == 1 else "QUARANTINED",
                        "mapping_method": "same_fixture_team_exact_normalized_name" if len(canonical) == 1 else "ambiguous_or_missing"})
    evidence = pd.DataFrame(player_evidence)
    player_xwalk = []
    if len(evidence):
        for pid, group in evidence.groupby("bzzoiro_player_id"):
            ids = group.canonical_player_id.dropna().unique(); names = group.bzzoiro_player_name.dropna().unique()
            # One stable canonical ID across independent fixture/team evidence is
            # sufficient. Missing evidence in another lineup is incompleteness,
            # not a conflicting identity; multiple canonical IDs quarantine it.
            status = "MAPPED" if len(ids) == 1 else "QUARANTINED"
            player_xwalk.append({"bzzoiro_player_id": pid, "bzzoiro_player_name": names[0] if len(names) else pd.NA,
                                 "canonical_player_id": ids[0] if status == "MAPPED" else pd.NA,
                                 "identity_status": status, "evidence_matches": group.canonical_match_id.nunique(),
                                 "mapping_method": "repeated_fixture_lineup_evidence" if status == "MAPPED" else "conflicting_or_incomplete_evidence"})
    player_xwalk = pd.DataFrame(player_xwalk)
    player_map = {} if player_xwalk.empty else dict(player_xwalk[player_xwalk.identity_status == "MAPPED"][["bzzoiro_player_id", "canonical_player_id"]].values)

    match_rows, team_rows, player_rows, shot_rows, checks = [], [], [], [], []
    for event in events:
        eid = event["id"]; match = mapped.get(eid); base = raw / "events" / str(eid)
        if match is None or not (base / "stats.json").exists() or not (base / "player_stats.json").exists(): continue
        stats = json.loads((base / "stats.json").read_text(encoding="utf-8")); psdoc = json.loads((base / "player_stats.json").read_text(encoding="utf-8"))
        meta = json.loads((base / "stats.meta.json").read_text(encoding="utf-8")); avg = stats.get("average_positions") or []
        raw_players = psdoc.get("player_stats", [])
        player_shot_total = sum(p.get("total_shots") or 0 for p in raw_players)
        player_stats_complete = (sum(p.get("minutes_played") or 0 for p in raw_players) >= 1800
                                 and abs(player_shot_total - len(stats.get("shotmap") or [])) <= 3)
        if not player_stats_complete:
            quarantined.append({"record_type": "player_stats", "provider_id": eid,
                                "reason": "implausible aggregate minutes; raw payload retained"})
        match_rows.append({"canonical_match_id": match.canonical_match_id, "bzzoiro_event_id": eid, "kickoff": event["event_date"],
                           "round": event.get("round_number"), "status": event.get("status"), "replaced_by": event.get("replaced_by"),
                           "provider_season_id": event.get("season_id"), "retrieved_at": meta["retrieved_at"], "source": "Bzzoiro v2"})
        by_team_players = {}
        for side in ("home", "away"):
            tstats = stats.get("stats", {}).get(side, {}); txg = tstats.get("xg") or {}
            tid = event[f"{side}_team_id"]; plist = [p for p in raw_players if p.get("team_id") == tid] if player_stats_complete else []
            by_team_players[side] = plist
            team_rows.append({"canonical_match_id": match.canonical_match_id, "bzzoiro_event_id": eid, "bzzoiro_team_id": tid,
                "club_id": match[f"{side}_club_id"], "opponent_id": match[f"{'away' if side == 'home' else 'home'}_club_id"], "is_home": side == "home",
                "xg": txg.get("actual"), "xg_estimated": txg.get("estimated"), "expected_goals": tstats.get("expected_goals"),
                "xgot": tstats.get("expected_goals_on_target"), "shots": tstats.get("total_shots"), "shots_on_target": tstats.get("shots_on_target"),
                "possession": tstats.get("ball_possession"), "passes": tstats.get("passes"), "average_positions_json": json.dumps(avg), "source": "Bzzoiro v2"})
            for p in plist:
                row = {"canonical_match_id": match.canonical_match_id, "bzzoiro_event_id": eid, "bzzoiro_player_id": p.get("player_id"),
                    "canonical_player_id": player_map.get(p.get("player_id")), "bzzoiro_team_id": tid, "club_id": match[f"{side}_club_id"],
                    "identity_status": "MAPPED" if p.get("player_id") in player_map else "QUARANTINED",
                    "minutes": p.get("minutes_played"), "participated": (p.get("minutes_played") or 0) > 0,
                    "xg": p.get("expected_goals"), "xa": p.get("expected_assists"), "shots": p.get("total_shots"), "shots_on_target": p.get("shots_on_target"),
                    "key_passes": p.get("key_pass"), "passes": p.get("total_pass"), "accurate_passes": p.get("accurate_pass"),
                    "tackles": p.get("total_tackle"), "interceptions": p.get("interception"), "recoveries": p.get("ball_recovery"), "rating": p.get("rating"),
                    "xg_state": state(p, "expected_goals"), "xa_state": state(p, "expected_assists"), "source": "Bzzoiro v2"}
                player_rows.append(row)
        for i, shot in enumerate(stats.get("shotmap") or []):
            side = "home" if shot.get("home") else "away"; pid = shot.get("player_id")
            shot_rows.append({"canonical_match_id": match.canonical_match_id, "bzzoiro_event_id": eid, "shot_index": i,
                "bzzoiro_player_id": pid, "canonical_player_id": player_map.get(pid), "club_id": match[f"{side}_club_id"],
                "minute": shot.get("min"), "added_minute": shot.get("added"), "x": (shot.get("pos") or {}).get("x") if isinstance(shot.get("pos"), dict) else None,
                "y": (shot.get("pos") or {}).get("y") if isinstance(shot.get("pos"), dict) else None,
                "shot_type": shot.get("type"), "situation": shot.get("sit"), "body_part": shot.get("body"), "xg": shot.get("xg"),
                "xgot": shot.get("xgot"), "xg_estimated": shot.get("xg_estimated"), "raw_json": json.dumps(shot), "source": "Bzzoiro v2"})
        for side in ("home", "away"):
            txg = (stats.get("stats", {}).get(side, {}).get("xg") or {}).get("actual")
            pxg = sum(p.get("expected_goals") or 0 for p in by_team_players[side])
            sxg = sum(s.get("xg") or 0 for s in (stats.get("shotmap") or []) if bool(s.get("home")) == (side == "home"))
            shots = sum((p.get("total_shots") or 0) for p in by_team_players[side]); mapshots = sum(bool(s.get("home")) == (side == "home") for s in (stats.get("shotmap") or []))
            checks.append({"canonical_match_id": match.canonical_match_id, "bzzoiro_event_id": eid, "side": side, "team_xg": txg,
                           "player_xg_sum": pxg, "shot_xg_sum": sxg, "team_player_xg_delta": None if txg is None else pxg-txg,
                           "player_shots": shots, "shotmap_shots": mapshots, "shot_count_delta": mapshots-shots,
                           "has_estimated_xg": bool(stats.get("xg_estimated")) or any(bool(s.get("xg_estimated")) for s in stats.get("shotmap") or []),
                           "player_stats_complete": player_stats_complete})

    outputs = {
        model/f"bzzoiro_match_{season}.csv": pd.DataFrame(match_rows), model/f"bzzoiro_team_match_{season}.csv": pd.DataFrame(team_rows),
        model/f"bzzoiro_player_match_{season}.csv": pd.DataFrame(player_rows), model/f"bzzoiro_shot_event_{season}.csv": pd.DataFrame(shot_rows),
        reference/f"bzzoiro_event_identity_{season}.csv": pd.DataFrame(event_xwalk), reference/f"bzzoiro_team_identity_{season}.csv": team_xwalk,
        reference/f"bzzoiro_player_identity_{season}.csv": player_xwalk, quality/f"bzzoiro_validation_{season}.csv": pd.DataFrame(checks),
        quality/f"bzzoiro_quarantine_{season}.csv": pd.DataFrame(quarantined),
    }
    for path, data in outputs.items(): path.parent.mkdir(parents=True, exist_ok=True); data.to_csv(path, index=False)
    mapped_players = 0 if player_xwalk.empty else int(player_xwalk.identity_status.eq("MAPPED").sum())
    summary = {"status": "PASS", "built_at": datetime.now(timezone.utc).isoformat(), "completed_matches": len(match_rows),
               "event_identity_mapped": len(event_xwalk), "team_identity_mapped": int(team_xwalk.bzzoiro_team_id.nunique()) if len(team_xwalk) else 0,
               "player_identity_mapped": mapped_players, "player_identity_total": len(player_xwalk), "player_rows": len(player_rows),
               "player_xg_present": int(pd.DataFrame(player_rows).get("xg", pd.Series(dtype=float)).notna().sum()),
               "player_xa_present": int(pd.DataFrame(player_rows).get("xa", pd.Series(dtype=float)).notna().sum()), "shot_rows": len(shot_rows),
               "complete_player_stat_matches": int(pd.DataFrame(checks).groupby('bzzoiro_event_id').player_stats_complete.first().sum()),
               "quarantined": len(quarantined) + (len(player_xwalk)-mapped_players)}
    (quality/f"bzzoiro_live_latest_{season}.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2)); return 0


def main(argv=None):
    p=argparse.ArgumentParser(); p.add_argument("--season",default="2627"); a=p.parse_args(argv); return build(a.season)
if __name__ == "__main__": raise SystemExit(main())
