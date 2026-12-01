"""Read-only, signature-cached adapter for current player research facts."""
from pathlib import Path

import pandas as pd
import streamlit as st

from analytics.players.period_reconciliation import (
    VERSION, reconcile_periods, restore_fantrax_detail, research_summary,
)


def input_paths(root):
    root = Path(root)
    model = root / "data/models/season_2627"
    return (
        model / "current_player_match_log_2627.csv",
        model / "current_player_season_summary_2627.csv",
        model / "current_player_weekly_2627.csv",
        model / "team_matches_2627.csv",
        root / "data/reference/fantrax_scoring_periods_2627.csv",
        model / "advanced/whoscored_match_2627.csv",
        root / "data/reference/fixture_schedule_history_2627.csv",
    )


@st.cache_data(show_spinner=False)
def _frames(paths, signatures, version=VERSION):
    # Signatures/version deliberately participate in cache invalidation.
    log, summary, weekly, fixtures, periods, matches, history = [pd.read_csv(p, low_memory=False) for p in paths]
    mapped = reconcile_periods(log, matches, fixtures, periods, history)
    restored = restore_fantrax_detail(mapped, weekly)
    return restored, research_summary(restored, summary)


def load_research(root):
    paths = input_paths(root)
    signatures = tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in paths)
    return _frames(tuple(str(p) for p in paths), signatures)


def player_period_research(data, season, log, summary):
    """Only the current Players research path opts in; historical/official loaders stay unchanged."""
    if str(season) != "2627" or log.empty or not hasattr(data, "resolve_path"):
        return log, summary
    path = data.resolve_path("current_player_match_log", season, "working")
    root = path.parents[3]
    return load_research(root)
