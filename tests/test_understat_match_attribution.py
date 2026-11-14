"""Cache-only regressions: no acquisition or production output writes."""
from pathlib import Path

import pandas as pd
import pytest

from fantrax.live.understat_live import build_understat_match_products, normalize_understat_matches, scoring_periods_from_league
from scripts.build_understat_live_products import player_assignment_gates
from scripts.build_whoscored_live_products import merge_understat_exact

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def inputs():
    raw = ROOT / "data/raw/understat/2627"
    return [pd.read_csv(path) for path in (
        raw / "understat_schedule_2627_ENG-Premier_League.csv",
        raw / "understat_player_match_stats_2627_ENG-Premier_League.csv",
        ROOT / "data/models/season_2627/premier_league_clubs_2627.csv",
        ROOT / "data/models/season_2627/team_matches_2627.csv",
        ROOT / "data/reference/player_registry_2627.csv",
    )]


def test_seven_observations_and_all_cached_match_integrity(inputs):
    identity, players, teams, unresolved = build_understat_match_products(*inputs, retrieved_at="test")
    assert (len(identity), len(teams), len(players)) == (40, 80, 1236)
    assert players.groupby("period").size().to_dict() == {1: 310, 2: 312, 3: 307, 4: 307}
    cases = [
        (31202, "068ym", "16363263", 3, "manchester_city", "HOME"),
        (31202, "05r94", "16363263", 3, "manchester_city", "HOME"),
        (31203, "06jgi", "16363638", 3, "nottingham_forest", "HOME"),
        (31211, "06jgi", "16363639", 4, "nottingham_forest", "AWAY"),
        (31212, "05t6z", "16363641", 4, "hull_city", "AWAY"),
        (31218, "068ym", "16363645", 4, "manchester_city", "AWAY"),
        (31218, "05r94", "16363645", 4, "manchester_city", "AWAY"),
    ]
    for match, player, canonical, period, club, venue in cases:
        rows = players[players.understat_match_id.eq(match) & players.fantrax_player_id.eq(player)]
        assert len(rows) == 1
        row = rows.iloc[0]
        assert row.canonical_match_id == "soccerdata:sofascore:" + canonical
        assert (row.period, row.canonical_club_id, row.venue) == (period, club, venue)
        assert pd.notna(row.opponent_id) and pd.notna(row.date)
    resolved = players.dropna(subset=["canonical_match_id", "fantrax_player_id"])
    assert not resolved.duplicated(["canonical_match_id", "fantrax_player_id"]).any()
    assert player_assignment_gates(players).passed.all()
    assert len(unresolved) > 0  # Player identity is independent of match assignment.
    source = inputs[1].set_index(["game_id", "player_id"]).sort_index()
    facts = players.assign(player_id=pd.to_numeric(players.understat_player_id)).set_index(["understat_match_id", "player_id"]).sort_index()
    for metric in ("minutes", "xg", "xa"):
        assert facts[metric].to_numpy() == pytest.approx(source[metric].to_numpy())
    assert facts.xgi.to_numpy() == pytest.approx((source.xg + source.xa).to_numpy())
    assert ((players.minutes > 0) & players.xg.eq(0)).any()


def test_assignment_gate_detects_unknown_match_team_without_losing_observation(inputs):
    inputs[1] = inputs[1].iloc[:1].copy()
    inputs[1]["team_id"] = 999999
    _, players, _, _ = build_understat_match_products(*inputs, retrieved_at="test")
    assert len(players) == 1 and players.canonical_match_id.isna().all()
    gates = player_assignment_gates(players).set_index("gate")
    for name in ("match_team_mismatch", "player_missing_match", "player_missing_period"):
        assert not gates.loc[name, "passed"] and gates.loc[name, "observed"] == "1"


def test_assignment_gate_rejects_resolved_duplicates(inputs):
    _, players, _, _ = build_understat_match_products(*inputs, retrieved_at="test")
    row = players.dropna(subset=["fantrax_player_id"]).iloc[:1]
    doubled = pd.concat([row, row], ignore_index=True)
    doubled.attrs = players.attrs.copy()
    gate = player_assignment_gates(doubled).set_index("gate").loc["duplicate_resolved_player_match"]
    assert not gate.passed and gate.observed == "2"


@pytest.mark.parametrize("key", ["canonical_match_id", "fantrax_player_id"])
@pytest.mark.parametrize("missing", [None, pd.NA, "", "   "])
def test_exact_merge_excludes_unresolved_keys(key, missing):
    good = dict(canonical_match_id="m1", fantrax_player_id="p1", xg=0.0, xa=0.2, xgi=0.2)
    bad = {**good, key: missing, "xg": 99.0}
    right = pd.DataFrame([good, bad, bad])
    left = pd.DataFrame([{"canonical_match_id": "m1", "fantrax_player_id": "p1"}, {"canonical_match_id": "m2", "fantrax_player_id": "p2"}])
    out = merge_understat_exact(left, right)
    assert out.understat_alignment.tolist() == ["EXACT_PLAYER_MATCH", "UNRESOLVED"]
    assert out.xg.iloc[0] == 0 and pd.isna(out.xg.iloc[1])
    # Even an identical unresolved left key must never match unresolved evidence.
    unresolved_left = pd.DataFrame([{k: bad[k] for k in ("canonical_match_id", "fantrax_player_id")}])
    result = merge_understat_exact(unresolved_left, right)
    assert result.understat_alignment.tolist() == ["UNRESOLVED"]


def test_exact_merge_rejects_duplicate_resolved_keys():
    row = dict(canonical_match_id="m1", fantrax_player_id="p1", xg=0, xa=0, xgi=0)
    with pytest.raises(pd.errors.MergeError):
        merge_understat_exact(pd.DataFrame([row]), pd.DataFrame([row, row]))


def test_weekly_club_uses_match_evidence(inputs):
    raw = inputs[1]
    raw = raw[raw.game_id.eq(31202) & raw.player_id.eq(11356)]
    periods = scoring_periods_from_league({"scoringPeriods": [{"number": 3, "startDate": "2026-09-04", "endDate": "2026-09-11"}]})
    weekly, _ = normalize_understat_matches(raw, periods, inputs[4], retrieved_at="test")
    assert weekly.iloc[0].club == "Manchester City"
    assert weekly.iloc[0].minutes == raw.iloc[0].minutes
    assert weekly.iloc[0].xgi == pytest.approx(raw.iloc[0].xg + raw.iloc[0].xa)


def test_canonical_period_change_preserves_match_side_attribution(inputs):
    inputs[3]=inputs[3].copy()
    mid='soccerdata:sofascore:16363644'
    inputs[3].loc[inputs[3].match_id.eq(mid),'fantrax_period']=42
    identity,players,teams,_=build_understat_match_products(*inputs,retrieved_at='test')
    selected=players[players.canonical_match_id.eq(mid)]
    assert not selected.empty and selected.period.eq(42).all()
    assert teams[teams.canonical_match_id.eq(mid)].period.eq(42).all()
    assert players.canonical_match_id.notna().all()
