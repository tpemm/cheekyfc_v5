"""Read-only adapters from registered/Phase 1B facts to the shared metric engine."""
from __future__ import annotations

from pathlib import Path
import json

import pandas as pd
import streamlit as st

from analytics.players.metric_contracts import METHODOLOGY_VERSION
from analytics.players.metric_engine import evaluate_player, observation_metric,observation_metrics
from analytics.players.windows import WindowSpec, resolve_window
from core.services.player_period_research import input_paths, load_research
from analytics.players.period_reconciliation import reconcile_periods
from analytics.players.windows import truth


COUNT_FIELDS = ("goals", "assists", "clean_sheets", "key_passes", "shots_on_target", "successful_dribbles",
                "tackles_won", "interceptions", "clearances", "aerial_wins", "accurate_crosses")


def metric_paths(root):
    root = Path(root)
    return (*input_paths(root), root / "data/quality/season_2627/weekly_period_status_2627.csv",
            root / "data/models/season_2627/provider_player_match_2627.csv",
            root / "data/models/season_2627/player_match_participation_2627.csv")


def selected_provider_metrics(provider_matches, season, scope_id):
    """Preserve count-based selection (Bzzoiro wins ties); composite samples stay aligned."""
    selected = {}
    choices = {}
    prepared={p:observation_metrics(provider_matches,("xg","xa","xgot","shots","xgi"),season=season,scope_id=scope_id,bases=("Total","Per 90"),provider=p) for p in ("UNDERSTAT","BZZOIRO")}
    for field in ("xg", "xa", "xgot", "shots"):
        counts = {p: pd.to_numeric(provider_matches.get(p.lower() + "_" + field,
            pd.Series(dtype=float)), errors="coerce").count() for p in ("UNDERSTAT", "BZZOIRO")}
        provider = "BZZOIRO" if counts["BZZOIRO"] > 0 and counts["BZZOIRO"] >= counts["UNDERSTAT"] else "UNDERSTAT"
        choices[field] = provider if counts[provider] else "MISSING"
        for basis in ("Total", "Per 90"):
            selected[(field, basis)] = prepared[provider][(field,basis)]
    same = choices["xg"] == choices["xa"] and choices["xg"] != "MISSING"
    for basis in ("Total", "Per 90"):
        # An empty compatible sample produces unavailable, never a mixed-provider xGI.
        selected[("xgi", basis)] = prepared[choices["xg"]][("xgi",basis)] if same else observation_metric(provider_matches.iloc[:0],"xgi",season=season,scope_id=scope_id,basis=basis,provider="UNDERSTAT")
    choices["xgi"] = choices["xg"] if same else "INCOMPATIBLE_PROVIDER_SAMPLES"
    return selected, choices


def summarize_window(log, weekly, fixtures, periods, period_status, provider_matches, spec, *, as_of,
                     player_ids=None, participation=None):
    """Shared current-season summary and typed metadata. Does not write any source."""
    scope = resolve_window("2627", spec, periods, period_status, fixtures, log, as_of=as_of)
    season_scope=resolve_window("2627",WindowSpec(),periods,period_status,fixtures,log,as_of=as_of)
    season_weekly=weekly[weekly.period.isin(season_scope.periods)]
    season_totals=season_weekly.groupby("fantrax_player_id").fantasy_points.sum(min_count=1)
    season_counts=season_weekly.groupby("fantrax_player_id").fantasy_points.count()
    if spec.kind in {"appearances", "starts", "team_matches"}:
        # These resolve independently for each player; no cross-player implicit last-N universe.
        global_filter = log.copy()
    else:
        global_filter = log[log.canonical_match_id.isin(scope.match_ids)].copy()
    week_groups = dict(tuple(weekly.groupby("fantrax_player_id")))
    evidence=log
    if participation is not None and not participation.empty:
        unused=participation[participation.unused_substitute.map(truth)]
        evidence=pd.concat([log,unused],ignore_index=True)
    log_groups = dict(tuple(evidence.groupby("fantrax_player_id")))
    provider = provider_matches.copy()
    # Phase 1B supplies context even where legacy provider rows have no period.
    if not provider.empty:
        context = log[["canonical_match_id", "fantrax_period"]].drop_duplicates("canonical_match_id")
        provider = provider.drop(columns="fantrax_period", errors="ignore").merge(context, on="canonical_match_id", how="left", validate="many_to_one")
    provider_groups = dict(tuple(provider.groupby("fantrax_player_id"))) if not provider.empty else {}
    ids = list(player_ids) if player_ids is not None else sorted(set(weekly.fantrax_player_id.dropna()))
    records, metadata, scoped_ids = [], {}, set()
    for pid in ids:
        own = log_groups.get(pid, log.iloc[:0])
        w = week_groups.get(pid, weekly.iloc[:0])
        selected = resolve_window("2627", spec, periods, period_status, fixtures, own, as_of=as_of,completed_match_ids=log.canonical_match_id.unique()) if spec.kind in {"appearances", "starts", "team_matches"} else scope
        sample = own[own.canonical_match_id.isin(selected.match_ids)]
        scoped_ids.update(sample.canonical_match_id)
        metrics = evaluate_player(own, w, selected, fixtures)
        record = {"fantrax_player_id": pid, "metric_scope_id": selected.scope_id,
                  "metric_scope_label": selected.label, "metric_scope_kind": spec.kind}
        record["season_context_scope_id"]=season_scope.scope_id
        record["season_fantasy_points_observed_subtotal"]=season_totals.get(pid)
        record["season_fantasy_points"]=season_totals.get(pid) if season_counts.get(pid,0)==len(season_scope.periods) and len(season_scope.periods) else None
        aliases = {"appearances": "games_played", "fantasy_points_per_appearance": "fantasy_points_per_game",
                   "ghost_points_per_appearance": "ghost_points_per_game", "starts_among_appearances": "start_percentage"}
        for name, result in metrics.items(): record[aliases.get(name, name)] = result.value
        # Legacy Per Game fields mean Per Appearance, now labeled accordingly in the UI.
        record["minutes_per_game"] = metrics["minutes"].value / metrics["appearances"].value if metrics["minutes"].value is not None and metrics["appearances"].value else None
        counts=observation_metrics(sample,COUNT_FIELDS,season="2627",scope_id=selected.scope_id)
        for field in COUNT_FIELDS:
            for basis, suffix in (("Total", ""), ("Per Start", "_per_start"), ("Per 90", "_per_90")):
                result = counts[(field,basis)]
                metrics[field + suffix] = result
                record[field + suffix] = result.value
            appearances = metrics["appearances"].value
            record[field + "_per_game"] = record[field] / appearances if record[field] is not None and appearances else None
        pm = provider_groups.get(pid, provider.iloc[:0])
        pm = pm[pm.canonical_match_id.isin(selected.match_ids)]
        expected, choices = selected_provider_metrics(pm, "2627", selected.scope_id)
        for (field, basis), result in expected.items():
            suffix = "_per_90" if basis == "Per 90" else ""
            record[field + suffix] = result.value
            metrics[field + suffix] = result
            record[field + "_provider"] = choices[field]
            record[field + "_observations"] = result.observed_observations
        # xGI / appearance and / start use the SAME provider/sample as xGI.
        enriched=pm.drop(columns="started",errors="ignore").merge(sample[["canonical_match_id","started"]],on="canonical_match_id",how="left",validate="one_to_one")
        rate_sets={p:observation_metrics(enriched,("xg","xa","xgi"),season="2627",scope_id=selected.scope_id,bases=("Total","Per Start"),provider=p) for p in ("UNDERSTAT","BZZOIRO")}
        for field in ("xg", "xa", "xgi"):
            choice = choices[field]
            compatible = pm if choice in {"UNDERSTAT", "BZZOIRO"} else pm.iloc[:0]
            for basis, suffix in (("Per Start", "_per_start"), ("Total", "_per_game")):
                # Provider rows do not carry started; join proven current participation.
                result = rate_sets[choice][(field,basis)] if choice in rate_sets else observation_metric(compatible.iloc[:0],field,season="2627",scope_id=selected.scope_id,basis=basis,provider="UNDERSTAT")
                record[field + suffix] = result.value
                if suffix == "_per_game":
                    record[field + suffix] = result.value / len(enriched) if result.value is not None and len(enriched) else None
        record["metric_quality"] = json.dumps({name: {"status": result.status, "exactness": result.exactness,
            "observed": result.observed_observations, "expected": result.expected_observations,
            "reason": result.reason} for name, result in metrics.items()}, sort_keys=True)
        metadata[str(pid)] = metrics
        records.append(record)
    scoped_log = global_filter if spec.kind not in {"appearances", "starts", "team_matches"} else log[log.canonical_match_id.isin(scoped_ids)].copy()
    scoped_weekly = weekly[weekly.period.isin(scope.periods)].copy()
    scoped_weekly.attrs["research_match_log"] = scoped_log
    return pd.DataFrame(records), scoped_log, scoped_weekly, metadata, scope


def scope_advanced_data(advanced, match_log):
    """Scope raw research observations; preaggregated role/set-piece context stays labeled season context."""
    ids=set(match_log.canonical_match_id) if not match_log.empty else set()
    out=dict(advanced)
    for key in ("supplemental", "pitch"):
        frame=out[key]
        if "canonical_match_id" in frame:out[key]=frame[frame.canonical_match_id.isin(ids)].copy()
    return out


@st.cache_data(show_spinner=False)
def _cached(root, signatures, label, cutoff, version=METHODOLOGY_VERSION):
    root = Path(root)
    log, _ = load_research(root)
    weekly = pd.read_csv(root / "data/models/season_2627/current_player_weekly_2627.csv", low_memory=False)
    fixtures = pd.read_csv(root / "data/models/season_2627/team_matches_2627.csv")
    periods = pd.read_csv(root / "data/reference/fantrax_scoring_periods_2627.csv")
    status = pd.read_csv(root / "data/quality/season_2627/weekly_period_status_2627.csv")
    provider = pd.read_csv(root / "data/models/season_2627/provider_player_match_2627.csv", low_memory=False)
    participation=pd.read_csv(root/"data/models/season_2627/player_match_participation_2627.csv",low_memory=False)
    matches=pd.read_csv(root/"data/models/season_2627/advanced/whoscored_match_2627.csv")
    history=pd.read_csv(root/"data/reference/fixture_schedule_history_2627.csv")
    participation=reconcile_periods(participation,matches,fixtures,periods,history)
    return summarize_window(log, weekly, fixtures, periods, status, provider, WindowSpec.from_label(label), as_of=cutoff,participation=participation)


def load_metric_window(root, label="Season", as_of=None):
    paths = metric_paths(root)
    code_root=Path(__file__).resolve().parents[2]
    code_paths=tuple(code_root/"analytics/players"/name for name in ("metric_engine.py","metric_contracts.py","windows.py","period_reconciliation.py"))+(Path(__file__),code_root/"core/services/player_period_research.py")
    signatures = tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in (*paths,*code_paths))
    stamp=pd.to_datetime(as_of,utc=True) if as_of is not None else pd.Timestamp.now(tz="UTC")
    # Results change only at relevant clock events or source revisions. Canonicalize
    # to the latest event, preserving exact boundaries without hourly lag/cache churn.
    model=Path(root)/"data/models/season_2627"
    boundaries=pd.read_csv(Path(root)/"data/reference/fantrax_scoring_periods_2627.csv")
    fixtures=pd.read_csv(model/"team_matches_2627.csv")
    statuses=pd.read_csv(Path(root)/"data/quality/season_2627/weekly_period_status_2627.csv")
    events=pd.concat([pd.to_datetime(boundaries.period_end,utc=True),pd.to_datetime(fixtures.kickoff_time,utc=True),
        pd.to_datetime(statuses.get("retrieved_at",pd.Series(dtype=str)),utc=True,errors="coerce")],ignore_index=True).dropna()
    past=events[events.le(stamp)]
    cutoff=past.max() if len(past) else pd.Timestamp("1900-01-01",tz="UTC")
    return _cached(str(root), signatures, label, cutoff.isoformat())


def overlay_metric_summary(frame, summary):
    from analytics.players.research_overview import SUMMARY_ALIASES
    base = frame.copy()
    # Clear every derived current-performance field, never context/identity/projection fields.
    stems=("fantasy_points","points","ghost","minutes","appearances","starts","start_percentage","start_rate",
        "substitute_appearances","goals","assists","shots","shots_on_target","key_passes","accurate_crosses",
        "successful_dribbles","tackles_won","interceptions","clearances","blocks","aerials_won","aerials_lost",
        "dispossessions","fouls_drawn","fouls_committed","yellow_cards","red_cards","clean_sheets","goals_against",
        "saves","penalties_saved","penalties_missed","own_goals","xg","xa","xgi","rating","understat_minutes")
    fields=[c for c in base if c.startswith("current_") and any(c=="current_"+stem or c.startswith("current_"+stem+"_") for stem in stems)]
    base = base.drop(columns=fields, errors="ignore")
    mapping = {**SUMMARY_ALIASES, "fantasy_points_per_gw": "current_points_per_gw", "minutes_per_game": "current_minutes_per_game"}
    payload = summary.rename(columns=mapping).copy()
    # Provider cards use these legacy names; avoid stale full-season fields.
    keep = [c for c in payload if c == "fantrax_player_id" or c.startswith(("current_", "metric_","season_context_","season_fantasy_points"))
            or c.endswith(("_provider", "_observations")) or c in {"xgot", "shots"}]
    payload = payload[keep]
    base = base.drop(columns=[c for c in payload if c != "fantrax_player_id" and c in base], errors="ignore")
    return base.merge(payload, on="fantrax_player_id", how="left", validate="one_to_one")


def apply_metric_window(data, season, frame, weekly, log, summary, label):
    if str(season) != "2627" or log.empty or not hasattr(data, "resolve_path"):
        return frame, log, weekly, summary, "No canonical metric window available"
    root = data.resolve_path("current_player_match_log", season, "working").parents[3]
    scoped_summary, scoped_log, scoped_weekly, _, scope = load_metric_window(root, label)
    return overlay_metric_summary(frame, scoped_summary), scoped_log, scoped_weekly, scoped_summary, scope.label
