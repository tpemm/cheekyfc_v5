"""Canonical, cache-only research reconciliation; source frames are never mutated."""
from __future__ import annotations

import pandas as pd

from fantrax.live.ghost import derive_return_ghost
from fantrax.live.player_participation import add_canonical_rates, starter_observation_rates

VERSION = "player-period-v1"


class ReconciliationConflict(ValueError):
    """Authoritative evidence conflicts; callers must not publish results."""


def reconcile_periods(observations, matches, fixtures, periods, history=None):
    """Preserve valid assignments; unresolved evidence stays explicit, conflicts fail closed."""
    keys = ["canonical_match_id", "canonical_player_id"]
    if observations.duplicated(keys).any():
        raise ReconciliationConflict("Duplicate player-match identity")
    if matches.canonical_match_id.duplicated().any() or fixtures.match_id.duplicated().any():
        raise ReconciliationConflict("Duplicate canonical fixture identity")
    starts = pd.to_datetime(periods.period_start, utc=True, errors="raise")
    ends = pd.to_datetime(periods.period_end, utc=True, errors="raise")
    ordered = pd.DataFrame({"start": starts, "end": ends}).sort_values("start")
    if (starts.isna().any() or ends.isna().any() or ends.lt(starts).any()
            or periods.period.duplicated().any()
            or (ordered.start.iloc[1:].reset_index(drop=True)
                <= ordered.end.iloc[:-1].reset_index(drop=True)).any()):
        raise ReconciliationConflict("Invalid or overlapping authoritative scoring periods")
    fixture = fixtures.set_index("match_id")
    acquired = matches.set_index("canonical_match_id")
    out = observations.copy()
    old = pd.to_numeric(out.get("fantrax_period", pd.Series(index=out.index, dtype=float)), errors="coerce")
    # Preserve the baseline across repeat application, including prior missingness.
    if "original_fantrax_period" not in out:
        out["original_fantrax_period"] = old
    out["period_mapping_status"] = "UNRESOLVED_FIXTURE"
    out["period_mapping_method"] = "CANONICAL_ID_ACCEPTED_KICKOFF_FANTRAX_BOUNDARIES"
    out["period_mapping_source"] = "canonical fixtures + Fantrax getLeagueInfo"
    out["period_mapping_version"] = VERSION
    for column in ("period_kickoff_utc", "period_schedule_revision", "period_schedule_source", "period_schedule_state"):
        out[column] = pd.Series(pd.NA, index=out.index, dtype="object")
    for mid in out.canonical_match_id.dropna().unique():
        mask = out.canonical_match_id.eq(mid)
        if mid not in fixture.index or mid not in acquired.index:
            if old[mask].notna().any():
                raise ReconciliationConflict(f"Cannot validate existing period: {mid}")
            continue
        f, m = fixture.loc[mid], acquired.loc[mid]
        if (f.home_club_id != m.home_club_id or f.away_club_id != m.away_club_id):
            raise ReconciliationConflict(f"Home/away orientation conflict: {mid}")
        clubs = out.loc[mask, "club_id"]
        if not clubs.isin([f.home_club_id, f.away_club_id]).all():
            raise ReconciliationConflict(f"Player club orientation conflict: {mid}")
        state = f.get("schedule_state")
        if state not in {"CURRENT", "ACCEPTED_RESCHEDULE"}:
            if old[mask].notna().any():
                raise ReconciliationConflict(f"Unaccepted schedule for existing assignment: {mid}")
            out.loc[mask, "period_mapping_status"] = "UNRESOLVED_SCHEDULE"
            continue
        kickoff = pd.to_datetime(f.get("kickoff_time"), utc=True, errors="coerce")
        if pd.isna(kickoff):
            if old[mask].notna().any():
                raise ReconciliationConflict(f"Missing kickoff for existing assignment: {mid}")
            out.loc[mask, "period_mapping_status"] = "UNRESOLVED_KICKOFF"
            continue
        revision = f.get("schedule_revision")
        if pd.notna(revision):
            if history is None:
                raise ReconciliationConflict(f"Schedule revision evidence required: {mid}")
            evidence = history[history.canonical_match_id.eq(mid) & history.revision.eq(revision)]
            if (len(evidence) != 1 or evidence.decision.iloc[0] != "ACCEPTED_RESCHEDULE"
                    or pd.to_datetime(evidence.proposed_kickoff.iloc[0], utc=True) != kickoff
                    or (pd.notna(evidence.new_fantrax_period.iloc[0])
                        and evidence.new_fantrax_period.iloc[0] != f.fantrax_period)):
                raise ReconciliationConflict(f"Schedule revision contradicts fixture: {mid}")
        elif state == "ACCEPTED_RESCHEDULE":
            raise ReconciliationConflict(f"Accepted reschedule lacks revision evidence: {mid}")
        dates = pd.to_datetime(out.loc[mask, "date"], utc=True, errors="coerce")
        if (pd.to_datetime(m.date, utc=True).date() != kickoff.date()
                or pd.to_datetime(f.date, utc=True).date() != kickoff.date()
                or dates.isna().any() or dates.dt.date.ne(kickoff.date()).any()):
            raise ReconciliationConflict(f"Observed match date conflicts with accepted kickoff: {mid}")
        hit = periods.loc[starts.le(kickoff) & ends.ge(kickoff)]
        if len(hit) != 1:
            if old[mask].notna().any():
                raise ReconciliationConflict(f"Existing assignment outside scoring windows: {mid}")
            out.loc[mask, "period_mapping_status"] = "UNRESOLVED_PERIOD"
            continue
        candidate = int(hit.period.iloc[0])
        if pd.notna(f.get("fantrax_period")) and float(f.fantrax_period) != candidate:
            raise ReconciliationConflict(f"Canonical period contradicts authoritative boundary: {mid}")
        if old[mask].dropna().ne(candidate).any():
            raise ReconciliationConflict(f"Existing player period contradicts canonical evidence: {mid}")
        out.loc[mask, "fantrax_period"] = candidate
        out.loc[mask, "period_mapping_status"] = "VALIDATED"
        out.loc[mask, "period_kickoff_utc"] = kickoff.isoformat()
        out.loc[mask, "period_schedule_revision"] = f.get("schedule_revision", pd.NA)
        out.loc[mask, "period_schedule_source"] = f.get("schedule_source", pd.NA)
        out.loc[mask, "period_schedule_state"] = state
    out["fantrax_period"] = pd.to_numeric(out.fantrax_period, errors="coerce").astype("Int64")
    # Count ALL canonical opportunities, never just acquired matches.
    opportunities = pd.concat([
        fixtures[["match_id", "fantrax_period", side]].rename(columns={side: "club_id"})
        for side in ("home_club_id", "away_club_id")
    ], ignore_index=True)
    counts = opportunities.groupby(["club_id", "fantrax_period"]).match_id.nunique()
    out["club_period_fixture_count"] = [counts.get((c, p), 0) if pd.notna(p) else 0
                                         for c, p in zip(out.club_id, out.fantrax_period)]
    player_counts = out.groupby(["fantrax_player_id", "fantrax_period"]).canonical_match_id.transform("nunique")
    # Unknown-period fixtures for a player's club prevent proving uniqueness.
    unknown_clubs = set(opportunities.loc[opportunities.fantrax_period.isna(), "club_id"])
    safe = (out.period_mapping_status.eq("VALIDATED") & out.fantrax_player_id.notna()
            & out.canonical_player_id.notna() & out.club_period_fixture_count.eq(1)
            & player_counts.eq(1) & ~out.club_id.isin(unknown_clubs))
    out["attribution_status"] = "AMBIGUOUS_MULTI_FIXTURE_OR_UNRESOLVED"
    out.loc[safe, "attribution_status"] = "EXACT_SINGLE_FIXTURE_PERIOD"
    return out


def restore_fantrax_detail(mapped, weekly):
    """Restore proven detail, preserving identity and existing official point values."""
    keys = ["fantrax_player_id", "period"]
    if weekly.duplicated(keys).any():
        raise ReconciliationConflict("Duplicate Fantrax player-period observations")
    out = mapped.copy()
    fields = [c for c in weekly if c not in {"fantrax_player_id", "period"}]
    detail = weekly.rename(columns={"period": "fantrax_period", **{c: f"_ft_{c}" for c in fields}})
    out = out.merge(detail, on=["fantrax_player_id", "fantrax_period"], how="left", validate="many_to_one")
    safe = out.attribution_status.eq("EXACT_SINGLE_FIXTURE_PERIOD")
    detailed = safe & out._ft_current_manager_id.notna()
    out["fantrax_detail_status"] = "NO_DETAILED_OBSERVATION"
    out.loc[~safe, "fantrax_detail_status"] = "NOT_MATCH_ATTRIBUTABLE"
    out.loc[detailed, "fantrax_detail_status"] = "RESTORED_FANTRAX_DETAIL"
    points = pd.to_numeric(out._ft_fantasy_points, errors="coerce")
    existing = pd.to_numeric(out.fantrax_points, errors="coerce")
    conflict = safe & existing.notna() & points.notna() & existing.sub(points).abs().gt(.01)
    if conflict.any():
        raise ReconciliationConflict("Official FPts conflict: " + ", ".join(out.loc[conflict, "canonical_match_id"].unique()))
    # Ambiguous period-valued fantasy fields must never survive as match facts.
    fantasy_fields = ("fantrax_points", "ghost_points", "goals", "assists", "clean_sheets",
                      "key_passes", "shots_on_target", "successful_dribbles", "tackles_won",
                      "interceptions", "clearances", "aerial_wins", "accurate_crosses")
    for field in fantasy_fields:
        if field in out:
            out.loc[~safe, field] = float("nan")
    out.loc[~safe, "fantrax_points_source"] = "NOT_MATCH_ATTRIBUTABLE"
    out.loc[safe & existing.isna() & points.notna(), "fantrax_points"] = points
    out.loc[safe & points.notna(), "fantrax_points_source"] = "FANTRAX_PLAYER_PERIOD_MATCH_ATTRIBUTABLE"
    for field in ("fantasy_points", "ghost_points", "assists", "clean_sheets", "goals", "key_passes",
                  "shots_on_target", "successful_dribbles", "tackles_won", "interceptions", "clearances",
                  "aerials_won", "accurate_crosses"):
        col = f"_ft_{field}"
        if col in out:
            out[f"weekly_{field}"] = out[col].where(safe)
    aliases = {"aerial_wins": "aerials_won"}
    for field in ("minutes", "goals", "assists", "clean_sheets", "key_passes", "shots_on_target",
                  "successful_dribbles", "tackles_won", "interceptions", "clearances", "aerial_wins",
                  "accurate_crosses", "blocks", "dispossessions", "yellow_cards", "red_cards", "saves",
                  "penalties_saved"):
        column = f"_ft_{aliases.get(field, field)}"
        if column not in out:
            continue
        values = pd.to_numeric(out[column], errors="coerce")
        selected = detailed & values.notna()
        if field not in out:
            out[field] = float("nan")
        out.loc[selected, field] = values[selected]
        out.loc[selected, f"{field}_source"] = "FANTRAX_DETAILED_MATCH_ATTRIBUTABLE"
        if field in {"assists", "clean_sheets"}:
            source = "assist_source" if field == "assists" else "clean_sheet_source"
            out.loc[selected, source] = "FANTRAX_DETAILED_MATCH_ATTRIBUTABLE"
    out.loc[detailed & out._ft_assists.notna(), "assist_semantics"] = "FANTRAX_FANTASY_ASSIST"
    # Period start counts may validate but never rewrite an observed lineup silently.
    start = pd.to_numeric(out._ft_start, errors="coerce")
    if (detailed & start.notna() & start.ne(out.started.astype(int))).any():
        raise ReconciliationConflict("Fantrax start count conflicts with observed lineup")
    for field in ("player_name", "club", "current_manager_id", "current_manager_name", "roster_status"):
        col = f"_ft_{field}"
        if col in out:
            out.loc[safe & out[col].notna(), field] = out.loc[safe & out[col].notna(), col]
    exact_ghost = pd.to_numeric(out._ft_ghost_points, errors="coerce").where(detailed)
    for index in out.index[safe]:
        row = out.loc[index]
        result = derive_return_ghost(fantasy_points=row.fantrax_points, position=row.fantrax_position,
            goals=row.goals, assists=row.assists, clean_sheets=row.clean_sheets,
            exact_ghost=exact_ghost.loc[index],
            assist_semantics="FANTRAX_FANTASY_ASSIST" if detailed.loc[index] and pd.notna(row.get("_ft_assists")) else "OFFICIAL_ASSIST",
            appeared=bool(row.appeared), season=str(row.season))
        for field, value in result.items():
            out.loc[index, field] = value
        out.loc[index, "ghost_component_coverage"] = result["ghost_return_completeness"]
    out.loc[~safe, "ghost_points_source"] = "AMBIGUOUS_PERIOD_NOT_MATCH_ATTRIBUTABLE"
    return out.drop(columns=[c for c in out if c.startswith("_ft_")])


def research_summary(log, baseline):
    """Refresh existing summary definitions only; no new statistical methodology."""
    out = baseline.copy().set_index("fantrax_player_id")
    aliases = {"fantasy_points": "fantrax_points", "games_played": "appeared", "starts": "started"}
    totals = [c for c in baseline if c in log and pd.api.types.is_numeric_dtype(baseline[c])
              and c not in {"rating", "ghost_component_coverage"}]
    totals = [c for c in totals if "_per_" not in c and c not in {"start_percentage", "understat_matches"}]
    for target in set(totals) | set(aliases):
        field = aliases.get(target, target)
        if field not in log:
            continue
        value = pd.to_numeric(log[field], errors="coerce").groupby(log.fantrax_player_id).sum(min_count=1)
        out.loc[value.index, target] = value
    # Existing summary requires complete expected-stat coverage; preserve that rule.
    for metric in ("xg", "xa", "xgi"):
        counts = log.groupby("fantrax_player_id")[metric].count()
        out.loc[counts.index[counts.lt(out.loc[counts.index, "games_played"])], metric] = float("nan")
    out = out.reset_index()
    metrics = tuple(c for c in ("fantasy_points", "ghost_points", "goals", "assists", "clean_sheets",
        "key_passes", "shots_on_target", "successful_dribbles", "tackles_won", "interceptions",
        "clearances", "aerial_wins", "accurate_crosses", "xg", "xa", "xgi") if c in out)
    out = starter_observation_rates(add_canonical_rates(out, metrics), log)
    out["start_percentage"] = out.starts * 100 / out.games_played.where(out.games_played.gt(0))
    return out
