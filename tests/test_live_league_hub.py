from __future__ import annotations

import pandas as pd
from pathlib import Path

from fantrax.live.league_analytics import monthly_race_preview
from views.live_league_hub import build_live_hub_model, displayed_jesters, hub_period, latest_monthly_winner, league_table_html, _monthly_top_three
from fantrax.live.league_analytics import active_ghost_per_gameweek, first_league_kickoffs, jester_awards, manager_of_month_awards, official_award_weeks

ROOT = Path(__file__).resolve().parents[1]


def test_live_hub_model_uses_latest_registered_period_and_builds_stories():
    standings = pd.DataFrame([
        {"period": 1, "rank": 2, "manager": "Ada", "wins": 0, "draws": 0, "losses": 1, "fantasy_points_for": 40, "fantasy_points_against": 50},
        {"period": 2, "rank": 1, "manager": "Ada", "wins": 1, "draws": 0, "losses": 1, "fantasy_points_for": 100, "fantasy_points_against": 90},
        {"period": 2, "rank": 2, "manager": "René", "wins": 1, "draws": 0, "losses": 1, "fantasy_points_for": 90, "fantasy_points_against": 100},
    ])
    weeks = pd.DataFrame([
        {"period": 1, "manager": "Ada", "total_score": 40, "result": "L", "rank_after_week": 2},
        {"period": 2, "manager": "Ada", "total_score": 60, "result": "W", "rank_after_week": 1},
        {"period": 2, "manager": "René", "total_score": 55, "result": "L", "rank_after_week": 2},
    ])
    matchups = pd.DataFrame([{"status": "completed", "home_manager": "Ada", "away_manager": "René", "margin": 5}])

    model = build_live_hub_model(pd.DataFrame(), standings, matchups, weeks)

    assert model["standings"]["period"].unique().tolist() == [2]
    assert model["managers"].iloc[0]["manager"] == "Ada"
    assert model["managers"].iloc[0]["average_score_numeric"] == 50
    assert {item[0] for item in model["highlights"]} >= {"Highest Score", "Closest Match"}
    assert list(model["position_history"].index) == [1, 2]


def test_live_hub_model_handles_preseason_rows_without_period_or_scores():
    teams = pd.DataFrame([{"manager_name": "Zoë", "fantasy_team_name": "Café XI"}])
    model = build_live_hub_model(teams, pd.DataFrame(), pd.DataFrame(), pd.DataFrame())
    assert model["managers"].iloc[0]["manager"] == "Zoë"
    assert model["highlights"] == []


def test_gw13_awards_use_reconciled_full_slates_and_stable_ids():
    model = ROOT / "data/models/season_2627"
    weeks = pd.read_csv(model / "manager_week_summary_2627.csv")
    matchups = pd.read_csv(model / "weekly_matchups_2627.csv")
    teams = pd.read_csv(model / "league_teams_2627.csv")
    eligible = official_award_weeks(weeks, matchups, teams.manager_id)
    history, leaders = jester_awards(eligible)
    assert [(name.split()[0], n) for name, n in zip(leaders.manager_name, leaders["count"], strict=True)][:2] == [
        ("epatel3", 5), ("Robertske", 3)]
    latest = history.iloc[0]
    assert (latest.period, latest.manager_name.replace("🤡", "").strip(), latest.weekly_score, latest.provisional) == (
        13, "The Facerockers", 61.5, True)
    facers = leaders[leaders.manager_name.str.contains("Facerockers")].iloc[0]
    assert (facers["count"], facers.gameweeks, facers.provisional_count, facers.provisional_gameweeks) == (1, [8], 1, [13])
    shown = displayed_jesters(leaders)
    assert shown.loc[shown.manager_id.eq(facers.manager_id), "gameweeks"].iat[0] == [8, 13]
    corrected = weeks.copy()
    corrected.loc[corrected.period.eq(13) & corrected.manager_id.eq(facers.manager_id), "fantasy_points"] = 70
    revised_games = matchups.copy()
    for side in ("home", "away"):
        mask = revised_games.period.eq(13) & revised_games[f"{side}_team_id"].eq(facers.manager_id)
        revised_games.loc[mask, f"{side}_score"] = 70
    revised = displayed_jesters(jester_awards(official_award_weeks(corrected, revised_games, teams.manager_id))[1])
    assert revised.loc[revised.manager_id.eq(facers.manager_id), "gameweeks"].iat[0] == [8]
    calendar = first_league_kickoffs(pd.read_csv(model / "team_matches_2627.csv"))
    awards = manager_of_month_awards(eligible, calendar=calendar, as_of="2026-12-03")
    assert [a["expected_gameweeks"] for a in awards[:4]] == [
        list(range(1, 6)), list(range(6, 10)), list(range(10, 13)), list(range(13, 19))]
    assert [[entry["manager_name"].replace("🤡", "").strip() for entry in a["winner"]] for a in awards[:3]] == [
        ["tpem"], ["Berkshire’s Club"], ["Up the Arse-nal"]]
    assert latest_monthly_winner(awards) == "November Manager of the Month: Up the Arse-nal"
    assert awards[3]["current"] and not awards[3]["included_completed_gws"]
    december = monthly_race_preview(awards[3], eligible)
    assert december["provisional"] and december["preview_gameweeks"] == [13]
    assert len(december["leaderboard"]) == 12 and december["winner"] is None
    matchups.loc[matchups[matchups.period.eq(13)].index[0], "status"] = "live"
    incomplete = official_award_weeks(weeks, matchups, teams.manager_id)
    assert incomplete.period.max() == 12
    empty = monthly_race_preview(awards[3], incomplete)
    assert not empty["provisional"] and not empty["leaderboard"]


def test_awards_preserve_ties_and_await_missing_scoring():
    scores = pd.DataFrame([
        dict(period=1, manager_id="a", manager_name="Ada", fantasy_points=10, result="T"),
        dict(period=1, manager_id="b", manager_name="Bea", fantasy_points=10, result="T"),
    ])
    history, counts = jester_awards(scores)
    assert history.tied.tolist() == [True, True]
    assert counts["count"].tolist() == [1, 1]
    assert displayed_jesters(counts).gameweeks.tolist() == [[1], [1]]
    calendar = pd.DataFrame({"period":[1, 2], "first_kickoff":["2026-08-27", "2026-09-30"]})
    awards = manager_of_month_awards(scores, calendar=calendar, as_of="2026-12-03")
    assert len(awards) == 9
    assert awards[0]["included_completed_gws"] == [1]
    assert awards[0]["winner"] is None and awards[0]["completion_state"] == "awaiting scoring"
    december = next(a for a in awards if a["current"])
    assert december["label"] == "December" and not december["leaderboard"]
    assert not any(a["current"] for a in manager_of_month_awards(scores, calendar=calendar, as_of="2027-07-01"))


def test_month_assignment_uses_first_pl_kickoff_in_uk_time():
    fixtures = pd.DataFrame({
        "competition": ["League Cup", "Premier League", "Premier League", "Premier League"],
        "fantrax_period": [9, 9, 9, 10],
        "kickoff_time": ["2026-09-30T18:00Z", "2026-10-31T20:00Z", "2026-11-01T15:00Z", "2026-09-30T23:30Z"],
    })
    calendar = first_league_kickoffs(fixtures)
    awards = manager_of_month_awards(pd.DataFrame(), calendar=calendar, as_of="2026-12-03")
    assert awards[0]["expected_gameweeks"] == []
    assert awards[1]["expected_gameweeks"] == [9, 10]
    assert awards[2]["expected_gameweeks"] == []


def test_league_hub_award_cards_open_their_detail_views(monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr("fantrax.live.config._runtime_streamlit_secrets", lambda: {})
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=45).run()
    app.sidebar.radio(key="page_nav").set_value("League Hub").run()
    assert not app.exception
    assert "5 Jesters" in app.button(key="hub_award_leader").label
    assert "epatel3" in app.button(key="hub_award_leader").label
    assert "61.5" in app.button(key="hub_award_latest").label
    assert "Provisional" not in app.button(key="hub_award_latest").label
    assert "Current · December" in app.button(key="hub_award_monthly").label
    assert "Provisional" not in app.button(key="hub_award_monthly").label
    assert not any("Provisional Results" in element.value for element in app.markdown)
    assert not any(expander.label == "Season Trends" for expander in app.expander)
    for key in ("latest", "leader", "monthly"):
        app.button(key=f"hub_award_{key}").click().run()
        assert not app.exception
        assert app.get("dialog")


def test_monthly_card_top_three_and_between_gameweek_period():
    assert _monthly_top_three({"leaderboard": []}) == []
    leaders = [{"manager_name": name, "wins": 1, "draws": 0, "losses": 0, "points": 110 - rank}
               for rank, name in enumerate(("B 🤡", "C", "A", "D"))]
    assert _monthly_top_three({"leaderboard": leaders}) == [
        ("1. B 🤡", "1–0–0", "110.0"), ("2. C", "1–0–0", "109.0"), ("3. A", "1–0–0", "108.0"),
    ]
    weeks = pd.DataFrame({"period":[13,14], "fantasy_points":[61.5,None]})
    assert hub_period(weeks, {"healthy":True, "current_period":14}) == 13


def test_ghost_rate_requires_full_active_coverage_at_matching_score_scope():
    weeks = pd.DataFrame({"period":[1, 2], "fantasy_points":[5., 7.]})
    active = pd.DataFrame({"period":[1, 2], "manager_id":["a", "a"], "fantrax_player_id":["p","p"],
        "period_complete":[True, True], "active_start":[True, True],
        "fantrax_points":[5., 7.], "ghost_points":[0., 6.]})
    assert active_ghost_per_gameweek(weeks, active) == 3.
    assert pd.isna(active_ghost_per_gameweek(weeks, active.iloc[:1]))
    assert pd.isna(active_ghost_per_gameweek(weeks, active.assign(ghost_points=[None, 6])))


def test_hub_table_embeds_movement_and_uses_form_gameweek():
    table = pd.DataFrame({"Rank": [1, 2], "Team": ["A & B 🤡", "Long Club 🤡🤡"],
                          "Movement": ["▲2", "—"], "Form": ["W", "L"]})
    table.attrs["form_gameweeks"] = [((14, "W"),), ((14, "L"),)]
    html = league_table_html(table)
    assert ">Movement<" not in html
    assert 'class="hub-form-period">GW14<' in html
    assert 'title="GW14 · Win"' in html
    assert "Most recent →" not in html
    assert "A &amp; B 🤡" in html and "▲2" in html
    assert 'class="hub-team-movement" style=""></span>' in html


def test_covered_ghost_keeps_only_independently_reconciled_weeks():
    from fantrax.live.league_analytics import covered_active_ghost
    weeks = pd.DataFrame({"period": [1, 2, 3, 4], "fantasy_points": [10, 6, 8, 9]})
    active = pd.DataFrame({
        "manager_id": ["a"] * 5, "period": [1, 2, 3, 3, 4],
        "fantrax_player_id": ["a", "a", "a", "a", "a"], "period_complete": [True] * 5,
        "active_start": [True] * 5, "fantrax_points": [10, 6, 4, 4, 8],
        "ghost_points": [0, None, 2, 2, 5],
    })
    assert covered_active_ghost(weeks, active) == {1: 0.0}


def test_ghost_cell_shows_numeric_value_with_coverage_only_in_tooltip():
    table = pd.DataFrame({"Team": ["The Facerockers", "Other"], "Movement": ["—", "—"],
                          "Form": ["W", "L"], "Ghost / GW": [76.7, pd.NA]})
    table.attrs["ghost_coverage"] = [(tuple(range(1, 11)), 13, 767.0), ((), 13, 0)]
    markup = league_table_html(table)
    assert 'title="10 of 13 GWs · 767.0 Ghost points · GW1, GW2' in markup
    assert 'GW9, GW10">76.7</span>' in markup
    assert "<small>10 of 13 GWs</small>" not in markup
    assert ">—</td>" not in markup
