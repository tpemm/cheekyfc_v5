from pathlib import Path

import pandas as pd
import pytest

from components.player_overview import cards_html
from core.services.player_overview import bzzoiro_overview_rate
from core.services.player_research_ui import ResearchUI


def test_provisional_rows_need_fixture_validation_and_same_model_fields():
    rows = pd.DataFrame([
        {"canonical_match_id":"old","fantrax_period":12,"fixture_validated":True,
         "bzzoiro_xg":0.0,"bzzoiro_xa":0.4,"bzzoiro_minutes":90,"player_snapshot_status":"RETAINED"},
        {"canonical_match_id":"gw13","fantrax_period":13,"fixture_validated":True,
         "bzzoiro_xg":0.1,"bzzoiro_xa":0.3,"bzzoiro_minutes":45,"player_snapshot_status":"PROVISIONAL"},
        {"canonical_match_id":"held","fantrax_period":13,"fixture_validated":False,
         "bzzoiro_xg":5.0,"bzzoiro_xa":5.0,"bzzoiro_minutes":90,"player_snapshot_status":"PROVISIONAL"},
        {"canonical_match_id":"sparse","fantrax_period":13,"fixture_validated":True,
         "bzzoiro_xg":None,"bzzoiro_xa":0.3,"bzzoiro_minutes":90,"player_snapshot_status":"PROVISIONAL"},
    ])
    result = bzzoiro_overview_rate(rows, {"held"}, {12, 13})
    assert result["value"] == pytest.approx(.8 * 90 / 135)
    assert result["coverage"] == {"observed":2,"expected":3}
    assert result["provisional_periods"] == [13]
    assert result["components"]["xg"]["coverage"]["observed"] == 2
    assert result["components"]["xa"]["coverage"]["observed"] == 3
    assert result["components"]["xg"]["denominator"] == 135
    assert result["components"]["xa"]["denominator"] == 225


def test_rebuilt_overview_doku_and_haaland():
    root = Path(__file__).resolve().parents[1]
    ui = ResearchUI(root, as_of="2026-12-04T15:45:00Z")
    doku = ui.overview_cards("06fup")
    sample = doku[4]["expected_display"]
    assert sample["coverage"] == {"observed":9,"expected":9}
    assert sample["denominator"] == 635
    assert sample["value"] == pytest.approx(.44672, abs=.0001)
    assert sample["provisional_periods"] == [13]
    assert doku[3]["native_participation"]["starts"] == 7
    assert "9/9 confirmed apps covered" in cards_html(doku)
    assert not doku[4]["publication_eligible"]
    rendered = cards_html(doku)
    assert "10.64" in rendered and "7 verified starts" in rendered
    assert "xG/90" in rendered and "xA/90" in rendered and "Provisional Bzzoiro" in rendered
    small = ui.overview_cards("06mnn")
    assert small[0]["native_participation"]["start_points"]["covered"] == 1
    assert "1 verified start" in cards_html(small) and "Unranked" in cards_html(small)
    assert small[0]["native_participation"]["start_points"]["value"] == 4.5
    haaland = ui.overview_cards("061vq")[4]["expected_display"]
    assert haaland["coverage"]["expected"] == 13
    assert haaland["coverage"]["observed"] > 8
    assert haaland["provisional_periods"] == [13]
    print("Haaland:", haaland)


def test_overview_admits_verified_provisional_provider_period_before_fantrax_close(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from core.services import player_overview as overview

    provider = tmp_path / "data/models/season_2627/provider_player_match_2627.csv"
    provider.parent.mkdir(parents=True)
    pd.DataFrame([
        dict(fantrax_player_id="p", canonical_match_id="a", fantrax_period=12, fixture_validated=True,
             bzzoiro_xg=.2, bzzoiro_xa=.1, bzzoiro_minutes=90, player_snapshot_status="RETAINED"),
        dict(fantrax_player_id="p", canonical_match_id="b", fantrax_period=13, fixture_validated=True,
             bzzoiro_xg=.1, bzzoiro_xa=.1, bzzoiro_minutes=45, player_snapshot_status="PROVISIONAL",
             period_finished_at="2026-12-03T21:51:00Z"),
    ]).to_csv(provider, index=False)
    log = pd.DataFrame([dict(fantrax_player_id="p", appeared=True, fantrax_period=12, canonical_match_id="a")])
    monkeypatch.setattr(overview, "_signatures", lambda paths: ())
    monkeypatch.setattr(overview, "_frames", lambda *args: (None,) * 8)
    monkeypatch.setattr(overview, "load_research", lambda root: (log, None))
    monkeypatch.setattr(overview, "resolve_window", lambda *args, **kwargs: SimpleNamespace(periods=(12,)))
    before = overview.overview_expected_bzzoiro(tmp_path, "p", "Season", as_of="2026-12-03T21:50:00Z")
    after = overview.overview_expected_bzzoiro(tmp_path, "p", "Season", as_of="2026-12-03T21:52:00Z")
    assert before["coverage"]["observed"] == 1 and before["provisional_periods"] == []
    assert after["coverage"]["observed"] == 2 and after["provisional_periods"] == [13]
