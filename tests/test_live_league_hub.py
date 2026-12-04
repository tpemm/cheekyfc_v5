from __future__ import annotations

import pandas as pd
from pathlib import Path

from views.live_league_hub import build_live_hub_model
from fantrax.live.league_analytics import first_league_kickoffs, jester_awards, manager_of_month_awards, official_award_weeks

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
    calendar = first_league_kickoffs(pd.read_csv(model / "team_matches_2627.csv"))
    awards = manager_of_month_awards(eligible, calendar=calendar, as_of="2026-12-03")
    assert [a["expected_gameweeks"] for a in awards[:4]] == [
        list(range(1, 6)), list(range(6, 10)), list(range(10, 13)), list(range(13, 19))]
    assert [[entry["manager_name"].replace("🤡", "").strip() for entry in a["winner"]] for a in awards[:3]] == [
        ["tpem"], ["Berkshire’s Club"], ["Up the Arse-nal"]]
    assert awards[3]["current"] and not awards[3]["included_completed_gws"]
    matchups.loc[matchups[matchups.period.eq(13)].index[0], "status"] = "live"
    incomplete = official_award_weeks(weeks, matchups, teams.manager_id)
    assert incomplete.period.max() == 12


def test_awards_preserve_ties_and_await_missing_scoring():
    scores = pd.DataFrame([
        dict(period=1, manager_id="a", manager_name="Ada", fantasy_points=10, result="T"),
        dict(period=1, manager_id="b", manager_name="Bea", fantasy_points=10, result="T"),
    ])
    history, counts = jester_awards(scores)
    assert history.tied.tolist() == [True, True]
    assert counts["count"].tolist() == [1, 1]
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
    assert "Provisional" in app.button(key="hub_award_latest").label
    assert "No eligible results yet" in app.button(key="hub_award_monthly").label
    for key, title in (("latest", "Weekly Jester history"), ("leader", "Season Jester leaderboard"),
                       ("monthly", "Season award calendar")):
        app.button(key=f"hub_award_{key}").click().run()
        assert not app.exception
        assert any(title in item.value for item in app.markdown)
