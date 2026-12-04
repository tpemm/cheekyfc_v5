import json
from types import SimpleNamespace

import pandas as pd

from core.services.player_fixture_participation import confirmed_squad, fixture_participation, summarize_fixtures
from core.services.player_overview import _period_participation


def test_starter_used_and_unused_substitute_require_matched_minutes():
    xi = [{"id": n} for n in range(11)]
    bench = [{"id": n} for n in range(11, 20)]
    payload = {"lineup_status": "confirmed", "lineups": {
        "home": {"team_id": 1, "players": xi, "substitutes": bench}}}
    stats = {n: 90 for n in range(11)} | {11: 25} | {n: 0 for n in range(12, 20)}
    roles, complete = confirmed_squad(payload, 1, stats)
    assert complete
    assert (roles[0], roles[11], roles[12]) == ("start", "substitute", "unused_bench")
    stats.pop(19)
    roles, complete = confirmed_squad(payload, 1, stats)
    assert not complete
    assert roles[11] == "substitute" and 12 not in roles


def test_double_gameweek_stays_at_period_grain_and_holds_incomplete_minutes():
    matches = [{"role": "start", "minutes": 80}, {"role": "substitute", "minutes": 25}]
    complete = summarize_fixtures(matches)
    assert (complete["appearances"], complete["starts"], complete["substitutes"], complete["minutes"]) == (2, 1, 1, 105)
    assert summarize_fixtures([matches[0], {"role": "unknown", "minutes": None}])["minutes"] is None
    weekly = pd.DataFrame([dict(fantrax_player_id="p", season_id="2627", period=13,
                                fantasy_points=-.5, fantasy_points_authority="FANTRAX_DETAILED_CSV")])
    log = pd.DataFrame(columns=["fantrax_player_id", "canonical_match_id", "fantrax_period", "attribution_status"])
    scope = SimpleNamespace(season="2627", periods=(13,), match_ids=())
    period = _period_participation(weekly, log, "p", scope, fixture_facts={("p", 13): complete})
    assert len(period) == 1 and period[13]["official_appearance_points"] == -.5


def test_club_at_period_controls_fixture_join_even_for_official_zero(tmp_path):
    reference = tmp_path / "data/reference"
    model = tmp_path / "data/models/season_2627"
    raw = tmp_path / "data/raw/bzzoiro/2627/events/123"
    for folder in (reference, model, raw):
        folder.mkdir(parents=True)
    people = [dict(registry_player_id=f"P{i}", fantrax_player_id=f"p{i}", season_id="2627")
              for i in range(21)]
    pd.DataFrame(people).to_csv(reference / "player_registry_2627.csv", index=False)
    pd.DataFrame([dict(bzzoiro_player_id=i, canonical_player_id=f"P{i}", identity_status="MAPPED")
                  for i in range(21)]).to_csv(reference / "bzzoiro_player_identity_2627.csv", index=False)
    pd.DataFrame([dict(bzzoiro_event_id=123, canonical_match_id="a")]).to_csv(
        reference / "bzzoiro_event_identity_2627.csv", index=False)
    cutoff = pd.Timestamp("2026-12-04T19:00Z")
    stamp = "2026-12-04T16:00Z"
    stats = [dict(canonical_match_id="a", club_id="club-a", bzzoiro_event_id=123, bzzoiro_team_id=1,
                  bzzoiro_player_id=i, canonical_player_id=f"P{i}", identity_status="MAPPED",
                  fixture_validated=True, payload_usable=True, minutes_state="REPORTED_VALUE" if i < 11 else "REPORTED_ZERO",
                  minutes=90 if i < 11 else 0, source_retrieved_at=stamp, payload_sha256="recorded",
                  player_snapshot_status="RETAINED", period_finished_at=None, fantrax_period=11)
             for i in range(20)]
    pd.DataFrame(stats).to_csv(model / "bzzoiro_player_match_2627.csv", index=False)
    lineup = {"event_id": 123, "lineup_status": "confirmed", "lineups": {"home": {
        "team_id": 1, "players": [{"id": i} for i in range(11)],
        "substitutes": [{"id": i} for i in range(11, 20)]}}}
    (raw / "lineups.json").write_text(json.dumps(lineup), encoding="utf8")
    (raw / "lineups.meta.json").write_text(json.dumps(dict(event_id=123, provider="bzzoiro", retrieved_at=stamp)), encoding="utf8")
    fixtures = pd.DataFrame([dict(match_id="a", fantrax_period=11, home_club_id="club-a", away_club_id="club-b")])
    clubs = pd.DataFrame([dict(fantrax_code="A", canonical_club_id="club-a"),
                          dict(fantrax_code="B", canonical_club_id="club-b")])
    weekly = pd.DataFrame([dict(fantrax_player_id=pid, season_id="2627", period=11, club="A",
                                fantasy_points=0) for pid in ("p0", "p12", "p20")])
    facts, coverage = fixture_participation(tmp_path, weekly, fixtures, clubs, (11,), cutoff)
    assert len(coverage) == 2
    assert facts["p0", 11]["role"] == "start"
    assert facts["p12", 11]["role"] == "unused_bench"
    assert facts["p20", 11]["role"] == "nonappearance"
    weekly.loc[weekly.fantrax_player_id.eq("p20"), "club"] = "B"
    moved, _ = fixture_participation(tmp_path, weekly, fixtures, clubs, (11,), cutoff)
    assert ("p20", 11) not in moved


def test_packaged_squads_work_without_private_cache(tmp_path):
    from pathlib import Path

    from core.services.player_fixture_participation import _confirmed_lineups, _packaged_squads

    evidence = _packaged_squads(Path(__file__).resolve().parents[1])
    assert set(evidence) == {str(event) for event in range(209635, 209655)}
    cutoff = pd.Timestamp("2026-12-04T19:00Z")
    torp, stamp, digest = _confirmed_lineups(tmp_path, 209639, cutoff, evidence)
    assert torp["lineup_status"] == "confirmed"
    assert 6425 in {player["id"] for player in torp["lineups"]["home"]["players"]}
    assert stamp == evidence["209639"]["retrieved_at"]
    assert digest == evidence["209639"]["local_lineup_sha256"]
    assert _confirmed_lineups(tmp_path, 209639, pd.Timestamp("2026-11-01T00:00Z"), evidence) == ({}, None, None)
