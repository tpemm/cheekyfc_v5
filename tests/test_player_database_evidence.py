from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from analytics.players.research_overview import current_club_frame
from analytics.players.windows import WindowSpec
from core.services.player_database import expected_display, expected_rows
from core.services.player_research_ui import ResearchUI
from views.players import filter_players, live_database_frame, sort_players

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "data/models/season_2627"


def test_current_club_filter_and_table_use_native_fantrax_club():
    players = pd.read_csv(MODEL / "live_player_analytics_2627.csv", low_memory=False)
    weekly = pd.read_csv(MODEL / "current_player_weekly_2627.csv", low_memory=False)
    clubs = pd.read_csv(MODEL / "premier_league_clubs_2627.csv")
    players = players.loc[players.fantrax_player_id.isin(["06mvz", "02lm7"])]
    table = current_club_frame(players, weekly, clubs)
    assert players.premier_league_club.eq("MCI").all()
    assert filter_players(table, club="TOT").fantrax_player_id.tolist() == ["06mvz"]
    assert filter_players(table, club="EVE").fantrax_player_id.tolist() == ["02lm7"]
    assert live_database_frame(table, "Per Start").Club.tolist() == table.premier_league_club.tolist()
    pd.testing.assert_series_equal(players.current_manager_name, table.current_manager_name)


def test_provisional_provider_joins_reported_zero_and_independent_minutes():
    facts = pd.DataFrame([
        dict(canonical_match_id="a", canonical_player_id="ca", fantrax_player_id="p", fantrax_period=12,
             fixture_validated=True, bzzoiro_xg=0.0, bzzoiro_xa=None, bzzoiro_minutes=30),
        dict(canonical_match_id="b", canonical_player_id="ca", fantrax_player_id="p", fantrax_period=13,
             fixture_validated=True, bzzoiro_xg=None, bzzoiro_xa=.4, bzzoiro_minutes=90,
             period_finished_at="2026-12-03T21:51:00Z"),
        dict(canonical_match_id="c", canonical_player_id="ca", fantrax_player_id="p", fantrax_period=13,
             fixture_validated=False, bzzoiro_xg=10, bzzoiro_xa=10, bzzoiro_minutes=90),
    ])
    log = pd.DataFrame([dict(canonical_match_id="a", canonical_player_id="ca", fantrax_player_id="p",
                             fantrax_period=12, appeared=True)])
    scope = SimpleNamespace(periods=(12,), match_ids=("a",), spec=WindowSpec())
    accepted = expected_rows(facts, log, scope, "BZZOIRO", "2026-12-04T16:00:00Z")
    assert accepted.canonical_match_id.tolist() == ["a", "b"]
    metrics = expected_display(accepted, "BZZOIRO", "scope")
    assert metrics["xg"][0].observed_subtotal == 0
    assert metrics["xg"][1].denominator == 30
    assert metrics["xa"][0].observed_subtotal == pytest.approx(.4)
    assert metrics["xa"][1].denominator == 90
    values = pd.DataFrame({"current_xg": [0, pd.NA, .4]})
    assert sort_players(values, "current_xg", False).index.tolist() == [2, 0, 1]


def test_database_uses_validated_late_bzzoiro_and_native_participation():
    players = pd.read_csv(MODEL / "live_player_analytics_2627.csv", low_memory=False)
    players = players.loc[players.fantrax_player_id.isin(["06mvz", "06fup"])]
    ui = ResearchUI(ROOT, as_of="2026-12-04T16:00:00Z")
    table = live_database_frame(ui.database_overlay(players), "Per Start")
    table.index = players.fantrax_player_id
    assert (table.loc["06mvz", "GP"], table.loc["06mvz", "Starts"]) == (5, 4)
    assert table.loc["06mvz", "FPts/Game"] == pytest.approx(10.70)
    assert "Fantrax period points cover 5 of 5 appearances" in table.loc["06mvz", "Research coverage"]
    from components.player_overview import cards_html
    from core.services.player_overview import _period_participation, _frames, _paths, _signatures
    from core.services.player_period_research import load_research
    from analytics.players.windows import resolve_window
    as_of = ui.service.population.query.as_of
    fixtures, _, periods, status, _, _, _, weekly = _frames(str(ROOT), _signatures(_paths(ROOT)))
    log, _ = load_research(ROOT)
    scope = resolve_window("2627", WindowSpec(), periods, status, fixtures, log, as_of=as_of)
    evidence = _period_participation(weekly, log, "06mvz", scope)
    assert {gw: row["official_appearance_points"] for gw, row in evidence.items()
            if row["appearances"]} == {3: 8.5, 4: 14.5, 5: 22.0, 6: 9.0, 11: -.5}
    assert sum(row["official_appearance_points"] or 0 for row in evidence.values()) == 53.5
    cards = ui.overview_cards("06mvz")
    assert cards[0]["native_participation"]["start_points"] == {"value": 13.5, "covered": 4}
    assert "13.50" in cards_html(cards) and "4 verified starts" in cards_html(cards)
    assert table.loc["06fup", "xG"] == pytest.approx(.9203)
    assert table.loc["06fup", "xA"] == pytest.approx(2.2315532)
    assert "635 min" in table.loc["06fup", "Research coverage"]
    assert pd.isna(table.loc["06fup", "Ghost/GW"])
