from types import SimpleNamespace

import pandas as pd

from components.player_database import database_html, form_tile
from core.services.player_database import form_records


def test_form_preserves_period_grain_ties_and_evidence_states():
    def row(pid, score, apps=1, starts=1, minutes=82):
        return dict(fantrax_player_id=pid, period=13, season_id="2627",
                    appearance_source="fantrax_weekly", start_source="fantrax_weekly",
                    minutes_source="fantrax_weekly", appearance=apps, start=starts,
                    minutes=minutes, fantasy_points=score, fantasy_points_authority="FANTRAX_DETAILED_CSV")

    weekly = pd.DataFrame([row(str(i), i) for i in range(18)] +
                          [row("18", 20, 2, 1, 109), row("19", 20, 1, 0, 27),
                           row("dnp", 0, 0, 0, 0), row("def", -2)])
    ids = {pid: SimpleNamespace(positions=("M",), default_position="M")
           for pid in [*map(str, range(20)), "dnp", "unknown"]}
    ids["def"] = SimpleNamespace(positions=("D",), default_position="D")
    log = pd.DataFrame(columns=["fantrax_player_id", "fantrax_period", "canonical_match_id",
                                "attribution_status"])
    scope = SimpleNamespace(season="2627", periods=(11, 12, 13), match_ids=())
    form = form_records(weekly, log, scope, ids)
    assert form["18"][13]["percentile"] == form["19"][13]["percentile"] == 97.5
    assert form["18"][13]["official_appearance_points"] == 20
    assert "1 starts, 1 substitute" in form_tile(13, form["18"][13])
    assert "pdb-top" in form_tile(13, form["19"][13])
    assert "↑ 27′" in form_tile(13, form["19"][13])
    assert "82′" in form_tile(13, form["0"][13])
    assert "pdb-bottom" in form_tile(13, form["0"][13])
    assert "pdb-mid" in form_tile(13, form["10"][13])
    assert "pdb-neutral" in form_tile(13, form["def"][13])
    assert "DNP" in form_tile(13, form["dnp"][13])
    assert "Participation, official points" in form_tile(13, form["unknown"].get(13))
    html = database_html(pd.DataFrame({"Player": ["<Player>", "Other"], "FPts/Game": [0, None]}),
                         ["0", "unknown"], scope.periods, form)
    assert "FPts/App" in html and "FPts/Game" not in html
    assert "<span>GW11</span><span>GW12</span><span>GW13</span>" in html
    assert 'data-sort="0.0">0</td>' in html and 'data-sort="">—</td>' in html
    assert "&lt;Player&gt;" in html


def test_partial_form_joins_period_scores_without_inventing_participation():
    records = [
        ("p", "2627", 11, 0.0), ("p", "2627", 12, -0.5), ("p", "2627", 13, 9),
        ("p", "2526", 11, 99), ("p", "2627", 13, 9),
    ]
    weekly = pd.DataFrame(records, columns=["fantrax_player_id", "season_id", "period", "fantasy_points"])
    weekly["fantasy_points_authority"] = "FANTRAX_DETAILED_CSV"
    log = pd.DataFrame(columns=["fantrax_player_id", "fantrax_period", "canonical_match_id", "attribution_status"])
    scopes = SimpleNamespace(season="2627", periods=(11, 12, 13), match_ids=())
    ids = {"p": SimpleNamespace(positions=("M",), default_position="M")}
    form = form_records(weekly, log, scopes, ids, provider={("p", 12): (2, 170), ("p", 13): (1, None)})["p"]
    assert form[11]["official_appearance_points"] == 0
    assert form[11]["appearances"] is None and form[11]["percentile"] is None
    assert "Participation unknown" in form_tile(11, form[11])
    assert form[12]["official_appearance_points"] == -0.5 and form[12]["appearances"] == 2
    assert "170′" in form_tile(12, form[12]) and "status unknown" in form_tile(12, form[12])
    assert form[13]["official_appearance_points"] is None
    assert "Official points unavailable" in form_tile(13, form[13])


def test_bzzoiro_gate_preserves_missing_minutes_for_partial_double_gameweek():
    from core.services.player_database import _validated_provider_appearances

    rows = pd.DataFrame([
        dict(fantrax_player_id=pid, canonical_player_id="FTX-" + pid, canonical_match_id="one",
             club_id=club, fantrax_period=13, fixture_validated=validated,
             period_finished_at="2026-12-03T22:00Z" if pid != "q" else None,
             player_snapshot_status="PROVISIONAL" if pid != "q" else "RETAINED",
             source_retrieved_at="2026-12-03T22:30Z", bzzoiro_minutes=minutes)
        for pid, club, validated, minutes in [("p", "A", True, 30), ("q", "B", True, 40),
                                               ("r", "A", False, 90), ("s", "C", True, 90),
                                               ("t", "A", True, 0)]
    ])
    fixtures = pd.DataFrame([
        ("one", 13, "A", "B"), ("two", 13, "C", "A"),
    ], columns=["match_id", "fantrax_period", "home_club_id", "away_club_id"])
    scope = SimpleNamespace(periods=(13,))
    assert _validated_provider_appearances(rows, fixtures, scope, pd.Timestamp("2026-12-04T00:00Z")) == {
        ("p", 13): (1, None), ("q", 13): (1, 40),
    }


def test_nonappearance_tiles_show_official_points_and_keep_reason():
    record = {"appearances": 0, "role": "nonappearance", "official_period_points": 0}
    assert "<strong>0</strong><small>DNP</small>" in form_tile(13, record)
    unused = form_tile(13, {**record, "role": "unused_bench"})
    assert "<strong>0</strong><small>DNP</small>" in unused
    assert "Confirmed unused Premier League substitute" in unused
    outside = form_tile(13, {**record, "fixture_observations": [{"role": "nonappearance"}]})
    assert "Confirmed outside the Premier League squad" in outside
    missing = form_tile(13, {**record, "official_period_points": None})
    assert "Official points unavailable" in missing and missing.endswith(">DNP</span>")
    unknown = form_tile(13, {"appearances": None, "role": "unknown", "percentile": None,
                            "source": "Fantrax", "position": "F", "peers": 0,
                            "official_appearance_points": 0})
    assert "<strong>0</strong><small>—</small>" in unknown and "Participation unknown" in unknown
