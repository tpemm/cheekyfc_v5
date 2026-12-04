"""Regression at the current website Overview entry point using retained evidence."""
from pathlib import Path

import pandas as pd
import pytest

from components.player_overview import cards_html
from core.services.player_overview import _native_participation
from core.services.player_research_ui import ResearchUI

ROOT = Path(__file__).resolve().parents[1]
AS_OF = "2026-12-04T04:00:00Z"


def test_doku_overview_recovers_period_detail_and_keeps_radar_gates(monkeypatch):
    ui = ResearchUI(ROOT, as_of=AS_OF)
    doku = ui.overview_cards("06fup")
    native = doku[3]["native_participation"]
    assert (native["starts"], native["substitutes"], native["covered"], native["requested"]) == (6, 2, 12, 12)
    assert native["start_minutes"] == {"value": pytest.approx(502 / 6), "covered": 6, "confirmed": 6}
    assert native["sub_minutes"]["value"] == 24.5
    assert doku[0]["value"] is None and not doku[0]["publication_eligible"]
    assert "Requires 5 proven starts" in " ".join(doku[0]["suppression_reasons"])
    assert doku[4]["provider"] == "BZZOIRO" and doku[4]["value"] == pytest.approx(.58203484)
    assert doku[4]["denominator"] == 396 and not doku[4]["publication_eligible"]
    assert doku[4]["coverage"]["observed"] == 6
    assert "9/9 confirmed apps covered" in cards_html(doku)
    assert "83.7" in cards_html(doku)
    understat = ResearchUI(ROOT, provider="UNDERSTAT", as_of=AS_OF).overview_cards("06fup")
    assert understat[4]["provider"] == "UNDERSTAT" and understat[4]["value"] is None
    tiles = {row["gameweek"]: row for row in ui.recent_tiles("06fup", n=10)}
    assert tiles[3]["participation_role"] == "nonappearance" and tiles[3]["score"] == 0
    assert tiles[5]["participation_role"] == "substitute"
    assert (tiles[11]["participation_role"], tiles[11]["score"]) == ("start", 9.0)
    assert (tiles[12]["participation_role"], tiles[12]["score"]) == ("start", 6.5)

    # A second rostered player has match-derived early weeks and newer native rows.
    haaland = ui.overview_cards("061vq")
    evidence = haaland[3]["native_participation"]
    assert (evidence["starts"], evidence["covered"]) == (12, 12)
    assert evidence["start_minutes"]["covered"] == 8
    assert evidence["start_minutes"]["value"] == pytest.approx(709 / 8)
    assert "Fantrax detailed player-period" in evidence["source"]
    assert {row["gameweek"]: row["score"] for row in ui.recent_tiles("061vq")}[12] == 19.0

    from core.services import player_overview
    read_frames = player_overview._frames
    def without_gw12(root, signatures):
        *frames, weekly = read_frames(root, signatures)
        return (*frames, weekly.loc[~(weekly.fantrax_player_id.eq("06fup") & weekly.period.eq(12))])
    monkeypatch.setattr(player_overview, "_frames", without_gw12)
    partial = player_overview.overview_participation(ROOT, "06fup", "Season", as_of=AS_OF)
    assert (partial["starts"], partial["covered"], partial["requested"]) == (5, 11, 12)
    assert partial["start_minutes"]["value"] == pytest.approx(436 / 5)
    doku[3]["native_participation"] = partial
    assert "11/12 GWs verified" in cards_html(doku)


def test_native_detail_keeps_partial_periods_unknown_and_preserves_grain():
    common = dict(fantrax_player_id="doku", appearance_source="fantrax_weekly",
                  start_source=None, source_fields="appearance,start,minutes", minutes_source="fantrax_weekly")
    weekly = pd.DataFrame([
        dict(common, period=1, appearance=0, start=0, minutes=0),
        dict(common, period=2, appearance=2, start=1, minutes=97),
        dict(common, period=3, appearance=1, start=1, minutes=90, source_fields="appearance,minutes"),
        dict(common, period=4, appearance=1, start=1, minutes=76),
        dict(common, period=4, appearance=1, start=1, minutes=90),
    ])
    evidence = _native_participation(weekly, "doku", range(1, 6))
    assert set(evidence) == {1, 2}
    assert evidence[1]["role"] == "nonappearance"
    assert evidence[2]["role"] == "mixed" and evidence[2]["minutes"] == 97
