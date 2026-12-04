"""Descriptive current Database facts over the existing research evidence."""
from pathlib import Path

import pandas as pd

from analytics.players.metric_contracts import finite
from analytics.players.metric_engine import observation_metrics
from analytics.players.windows import WindowSpec, resolve_window, truth
from core.services.player_overview import (
    _bzzoiro_provider_frame, _frames, _official_weekly_points, _paths, _period_participation, _signatures,
    summarize_participation,
)
from core.services.player_period_research import load_research

KEYS = ["fantrax_player_id", "canonical_player_id", "canonical_match_id"]
FIELDS = ("xg", "xa")


def expected_rows(provider_rows, log, scope, provider, as_of):
    """Select proven fixture/player keys without mixing expected models."""
    periods = set(scope.periods)
    matched = log.loc[log.appeared.map(truth) & log.fantrax_period.isin(periods)
                      & log.canonical_match_id.isin(scope.match_ids), KEYS]
    rows = provider_rows.merge(matched.assign(match_verified=True), on=KEYS, how="left",
                               validate="one_to_one")
    eligible = rows.match_verified.eq(True)
    if provider == "BZZOIRO" and "fixture_validated" in rows:
        validated = rows.fixture_validated.map(truth)
        if "period_finished_at" in rows:
            finished = pd.to_datetime(rows.period_finished_at, utc=True, errors="coerce")
            periods.update(rows.loc[validated & finished.le(pd.Timestamp(as_of)), "fantrax_period"]
                           .dropna().astype(int))
        if scope.spec.kind == "last_gws":
            periods = set(sorted(periods)[-scope.spec.n:])
        eligible = ((eligible & rows.fantrax_period.isna()) |
                    ((eligible | validated) & rows.fantrax_period.isin(periods)))
        eligible &= rows.fixture_validated.isna() | validated
    return rows.loc[eligible]


def expected_display(group, provider, scope_id):
    """Keep partial totals and independent paired-minute denominators descriptive."""
    if group.empty:
        return {}
    prefix = provider.lower() + "_"
    appeared = pd.to_numeric(group[prefix + "minutes"], errors="coerce").gt(0)
    group = group.assign(appeared=group.match_verified.eq(True) | appeared)
    facts = observation_metrics(group, FIELDS, season="2627", scope_id=scope_id,
                                bases=("Total", "Per 90"), provider=provider)
    return {field: (facts[field, "Total"], facts[field, "Per 90"]) for field in FIELDS}


def database_facts(root, window, provider, as_of):
    root = Path(root).resolve()
    fixtures, _, periods, status, _, _, _, weekly = _frames(str(root), _signatures(_paths(root)))
    log, _ = load_research(root)
    scope = resolve_window("2627", WindowSpec.from_label(window), periods, status, fixtures, log, as_of=as_of)
    path = root / "data/models/season_2627/provider_player_match_2627.csv"
    stat = path.stat()
    provider_rows = _bzzoiro_provider_frame(str(path), (stat.st_mtime_ns, stat.st_size))
    expected = expected_rows(provider_rows, log, scope, provider, as_of)
    expected_by_id = {str(pid): expected_display(group, provider, scope.scope_id)
                      for pid, group in expected.groupby("fantrax_player_id")}
    match_groups = dict(tuple(log.groupby("fantrax_player_id")))
    participation = {
        str(pid): summarize_participation(_period_participation(
            group, match_groups.get(pid, log.iloc[:0]), pid, scope), scope.periods)
        for pid, group in weekly.loc[weekly.period.isin(scope.periods)].groupby("fantrax_player_id")
    }
    return expected_by_id, participation


def _validated_provider_appearances(rows, fixtures, scope, cutoff):
    """Use the same validated Bzzoiro minutes evidence as Overview."""
    required = {"fixture_validated", "period_finished_at", "player_snapshot_status",
                "source_retrieved_at", "club_id", "fantrax_period",
                "canonical_player_id", "canonical_match_id", "fantrax_player_id", "bzzoiro_minutes"}
    if not required.issubset(rows):
        return {}
    finished = pd.to_datetime(rows.period_finished_at, errors="coerce", utc=True)
    minutes = pd.to_numeric(rows.bzzoiro_minutes, errors="coerce")
    retrieved = pd.to_datetime(rows.source_retrieved_at, errors="coerce", utc=True)
    retained = rows.player_snapshot_status.eq("RETAINED") & rows.period_finished_at.isna()
    # Older validated exports lack the later lifecycle timestamp. Their retained
    # acquisition and the completed Fantrax period already bound the observation.
    eligible_time = retrieved.le(cutoff) & (finished.le(cutoff) | retained)
    selected = rows.loc[rows.fixture_validated.map(truth) & eligible_time
                        & rows.fantrax_period.isin(scope.periods) & minutes.gt(0)
                        & rows.canonical_player_id.notna() & rows.fantrax_player_id.notna()
                        & ~rows.duplicated(["fantrax_player_id", "canonical_match_id"], keep=False)]
    schedule = fixtures.loc[fixtures.fantrax_period.isin(scope.periods)]
    clubs = pd.concat([schedule[["match_id", "fantrax_period", side]].rename(columns={side: "club_id"})
                       for side in ("home_club_id", "away_club_id")])
    eligible = selected.merge(clubs, left_on=["canonical_match_id", "fantrax_period", "club_id"],
                              right_on=["match_id", "fantrax_period", "club_id"], validate="many_to_one")
    counts = clubs.groupby(["fantrax_period", "club_id"]).match_id.nunique()
    result = {}
    for (pid, gw), group in eligible.groupby(["fantrax_player_id", "fantrax_period"]):
        if group.canonical_player_id.nunique() != 1:
            continue
        covered = len(group)
        complete = group.club_id.nunique() == 1 and covered == counts[gw, group.club_id.iloc[0]]
        total = sum(float(value) for value in group.bzzoiro_minutes)
        result[pid, gw] = (covered, total if complete else None)
    return result


def _augment_form_periods(weekly, scope, pid, records, provider):
    own = weekly
    if "season_id" in own:
        own = own.loc[own.season_id.astype(str).eq(str(scope.season))]
    unique = {int(row.period): row for row in own.loc[~own.period.duplicated(keep=False)].itertuples()}
    for gw in scope.periods:
        row = unique.get(gw)
        points = _official_weekly_points(row)
        record = records.get(gw)
        support = provider.get((pid, gw))
        if record is not None:
            if record["appearances"] == 0:
                record["official_period_points"] = points
            if support and record["appearances"] == support[0] and record["minutes"] is None and support[1] is not None:
                record.update(minutes=support[1], source=record["source"] + " + validated Bzzoiro minutes")
            continue
        native = getattr(row, "appearance_source", None) == "fantrax_weekly"
        apps = finite(getattr(row, "appearance", None)) if native else None
        count = int(apps) if apps is not None and apps.is_integer() and apps >= 0 else None
        minutes = finite(getattr(row, "minutes", None)) if getattr(row, "minutes_source", None) == "fantrax_weekly" else None
        source = "Fantrax detailed player-period" if count is not None else "Fantrax period scoring"
        if support and count != 0 and (count is None or count == support[0]):
            count = support[0]
            if minutes is None:
                minutes = support[1]
            source = "Validated Bzzoiro participation" if not native else source + " + validated Bzzoiro"
        if count is not None or points is not None:
            records[gw] = {"appearances": count, "starts": None, "substitutes": None,
                           "official_appearance_points": points, "minutes": minutes,
                           "role": "unknown", "source": source}


def form_records(weekly, log, scope, identities, position=None, *, provider=None, fixture_facts=None):
    """Build one period observation per player before any Database filters."""
    from analytics.players.research_comparison import resolve_percentiles

    weekly_groups = dict(tuple(weekly.loc[weekly.period.isin(scope.periods)].groupby("fantrax_player_id")))
    match_groups = dict(tuple(log.loc[log.canonical_match_id.isin(scope.match_ids)].groupby("fantrax_player_id")))
    observed = {
        pid: _period_participation(weekly_groups.get(pid, weekly.iloc[:0]),
                                   match_groups.get(pid, log.iloc[:0]), pid, scope, fixture_facts=fixture_facts)
        for pid in identities
    }
    if provider is not None:
        for pid, records in observed.items():
            _augment_form_periods(weekly_groups.get(pid, weekly.iloc[:0]), scope, pid, records, provider)
    pools = {}
    for pid, periods in observed.items():
        for gw, record in periods.items():
            points = record.get("official_appearance_points")
            if record["appearances"] and points is not None:
                for eligible in identities[pid].positions:
                    pools.setdefault((gw, eligible), {})[pid] = points
    ranks = {key: resolve_percentiles(pd.Series(values), "higher")[:2]
             for key, values in pools.items()}
    result = {}
    for pid, periods in observed.items():
        identity = identities[pid]
        cohort = position or identity.default_position
        cells = {}
        for gw, record in periods.items():
            ranking, peers = ranks.get((gw, cohort), (None, 0))
            percentile = None
            if cohort in identity.positions and ranking is not None and pid in ranking.index:
                raw = ranking.at[pid, "percentile"]
                if pd.notna(raw):
                    percentile = float(raw)
            cells[gw] = {**record, "percentile": percentile, "peers": peers, "position": cohort}
        result[pid] = cells
    return result


def database_form(root, identities, position, *, as_of=None, legacy=False, fixture_evidence=True):
    root = Path(root).resolve()
    fixtures, _, periods, status, _, clubs, _, weekly = _frames(str(root), _signatures(_paths(root)))
    log, _ = load_research(root)
    cutoff = pd.Timestamp.now(tz="UTC") if as_of is None else pd.to_datetime(as_of, utc=True)
    scope = resolve_window("2627", WindowSpec.from_label("Last 3"), periods, status, fixtures,
                           log, as_of=cutoff)
    path = root / "data/models/season_2627/provider_player_match_2627.csv"
    provider = {}
    if path.is_file() and not legacy:
        stat = path.stat()
        rows = _bzzoiro_provider_frame(str(path), (stat.st_mtime_ns, stat.st_size))
        provider = _validated_provider_appearances(rows, fixtures, scope, cutoff)
    from core.services.player_fixture_participation import fixture_participation

    facts, _ = fixture_participation(root, weekly, fixtures, clubs, scope.periods, cutoff) if fixture_evidence and not legacy else ({}, [])
    return scope.periods, form_records(weekly, log, scope, identities, position,
                                      provider=None if legacy else provider, fixture_facts=facts)
