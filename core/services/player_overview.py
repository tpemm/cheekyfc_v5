"""Read-only Overview period adapters. No tactical events or acquisition imports."""
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import pandas as pd
from analytics.players.period_tiles import period_tiles,upcoming_tiles,current_club,complete_schedule,scoring_period_evidence
from analytics.players.windows import resolve_window,WindowSpec,truth
from analytics.players.metric_contracts import finite
from analytics.players.eligibility import resolve_eligibility
from core.services.player_period_research import load_research
from core.services.player_comparison import historical_research_inputs


def _paths(root):
    root=Path(root);model=root/"data/models/season_2627"
    return (model/"team_matches_2627.csv",model/"team_fixtures_2627.csv",
        root/"data/reference/fantrax_scoring_periods_2627.csv",root/"data/quality/season_2627/weekly_period_status_2627.csv",
        root/"data/reference/fixture_schedule_history_2627.csv",root/"data/reference/premier_league_clubs_2627.csv",
        model/"live_player_analytics_2627.csv",root/"data/analytics/draft/fixture_difficulty_2627.csv",model/"current_player_weekly_2627.csv")


def _signatures(paths):
    root=Path(__file__).parents[2]
    code=(Path(__file__),*(root/name for name in ("analytics/players/period_tiles.py","analytics/players/windows.py","analytics/players/eligibility.py","analytics/teams/schedule_sync.py")))
    return tuple((str(p),p.stat().st_mtime_ns,p.stat().st_size) for p in (*paths,*code))


@lru_cache(maxsize=4)
def _frames(root,signatures):
    *paths, weekly_path = _paths(root)
    weekly_bytes = weekly_path.read_bytes()
    weekly_frame = pd.read_csv(BytesIO(weekly_bytes), low_memory=False)
    weekly_frame.attrs["scoring_revision"] = sha256(weekly_bytes).hexdigest()
    frames = [pd.read_csv(path, low_memory=False) for path in paths] + [weekly_frame]
    matches,fixtures,periods,status,history,clubs,identities,native,weekly=frames
    # Confidence is restored only through an exact club/opponent/date/venue
    # match to the existing model product. No new strength calculation occurs.
    lookup={str(int(row.football_data_team_id)):row.canonical_club_id for row in clubs.itertuples() if pd.notna(row.football_data_team_id)}
    def club(value):
        try:return lookup.get(str(int(value)))
        except (TypeError,ValueError):return None
    native=native.assign(club_id=native.team_id.map(club),opponent_id=native.opponent_id.map(club),
        date=pd.to_datetime(native.match_date,utc=True).dt.date.astype(str),home_away=native.venue.map({"Home":"H","Away":"A"}))
    keys=["club_id","opponent_id","date","home_away"]
    safe=native[~native.duplicated(keys,keep=False)]
    confidence=safe.set_index(keys).fixture_confidence.to_dict()
    fixtures=fixtures.copy()
    fixtures["fixture_confidence"]=[confidence.get(tuple(row)) for row in fixtures[keys].itertuples(index=False,name=None)]
    return matches,fixtures,periods,status,history,clubs,identities,weekly


def _clock(periods,status,matches,as_of):
    now=pd.Timestamp.now(tz="UTC") if as_of is None else pd.to_datetime(as_of,utc=True)
    events=pd.concat([pd.to_datetime(periods.period_end,utc=True),pd.to_datetime(matches.kickoff_time,utc=True),pd.to_datetime(status.retrieved_at,utc=True)],ignore_index=True).dropna()
    past=events[events.le(now)]
    return (past.max() if len(past) else pd.Timestamp("1900-01-01",tz="UTC")).isoformat()


@lru_cache(maxsize=64)
def _future_cached(root,signatures,club,cutoff):
    matches,fixtures,periods,status,history,clubs,identities,weekly=_frames(root,signatures)
    return upcoming_tiles(club,matches,fixtures,periods,status,as_of=cutoff,n=10,history=history,club_ids=tuple(clubs.canonical_club_id))


def fixture_tiles(root,player_id,n=5,*,as_of=None):
    if n not in {5,8,10}:raise ValueError("Fixture horizon must be five, eight or ten")
    root=str(Path(root).resolve());signatures=_signatures(_paths(root))
    matches,fixtures,periods,status,history,clubs,identities,weekly=_frames(root,signatures)
    from analytics.players.research_overview import current_club_frame
    current = identities.loc[identities.fantrax_player_id.astype(str).eq(str(player_id))]
    club,identity_source=current_club(player_id,current_club_frame(current,weekly,clubs),clubs)
    cutoff=_clock(periods,status,matches,as_of)
    result=deepcopy(_future_cached(root,signatures,club,cutoff))
    result["buckets"]=result["buckets"][:n];result["horizon"]=n
    result["identity_source"]=identity_source;result["player_id"]=player_id
    result["cache_clock_event"]=cutoff
    result["as_of"]=(pd.Timestamp.now(tz="UTC") if as_of is None else pd.to_datetime(as_of,utc=True)).isoformat()
    names=clubs.set_index('canonical_club_id').abbreviation.to_dict()
    for bucket in result['buckets']:
        for fixture in bucket['fixtures']:fixture['opponent_abbreviation']=names.get(fixture.get('opponent_id'))
    return result


def _official_weekly_points(row):
    authority = getattr(row, "fantasy_points_authority", None)
    if authority in {"FANTRAX_DETAILED_CSV", "FANTRAX_VERIFIED_LIVE_SCORING"}:
        return finite(getattr(row, "fantasy_points", None))
    return None


def _native_participation(weekly, player_id, periods):
    """Read native period participation without attributing it to a match."""
    own = weekly.loc[weekly.fantrax_player_id.astype(str).eq(str(player_id)) & weekly.period.isin(tuple(periods))]
    # Duplicate keys are unresolved as participation, independent of official scoring.
    proven = {}
    for row in own.loc[~own.period.duplicated(keep=False)].itertuples():
        if str(getattr(row, "appearance_source", "")) != "fantrax_weekly":
            continue
        start_source = getattr(row, "start_source", None)
        source_fields = str(getattr(row, "source_fields", "")).split(",")
        if str(start_source) != "fantrax_weekly" and not (pd.isna(start_source) and "start" in source_fields):
            continue
        apps, starts = finite(row.appearance), finite(row.start)
        if apps is None or starts is None or not (apps.is_integer() and starts.is_integer() and 0 <= starts <= apps):
            continue
        mins = finite(row.minutes) if str(getattr(row, "minutes_source", "")) == "fantrax_weekly" else None
        if mins is not None and (mins < 0 or (apps == 0 and mins != 0)):
            mins = None
        role = ("nonappearance" if apps == 0 else "substitute" if starts == 0
                else "start" if starts == apps else "mixed")
        proven[int(row.period)] = {
            "appearances": int(apps), "starts": int(starts), "substitutes": int(apps - starts),
            "minutes": mins, "role": role, "source": "Fantrax detailed player-period",
            "official_appearance_points": _official_weekly_points(row) if apps > 0 else None,
        }
    return proven


def _period_participation(weekly, log, player_id, scope, *, fixture_facts=None):
    own = weekly.loc[weekly.fantrax_player_id.astype(str).eq(str(player_id))
                     & weekly.period.isin(scope.periods)]
    if "season_id" in own:
        own = own.loc[own.season_id.astype(str).eq(str(scope.season))]
    proven = _native_participation(own, player_id, scope.periods)
    # This lookup remains at player-period grain and is shared by every
    # appearance; duplicate scores are unresolved even when they agree.
    official = {int(row.period): _official_weekly_points(row)
                for row in own.loc[~own.period.duplicated(keep=False)].itertuples()}
    # A verified single-fixture appearance can fill a period with no native
    # participation. Missing or unresolved fixtures cannot stand in for DNP.
    matches = log.loc[
        log.fantrax_player_id.astype(str).eq(str(player_id))
        & log.canonical_match_id.isin(scope.match_ids)
        & log.fantrax_period.isin(scope.periods)
        & log.attribution_status.eq("EXACT_SINGLE_FIXTURE_PERIOD")
    ]
    if "season" in matches:
        matches = matches.loc[matches.season.astype(str).eq(str(scope.season))]
    for row in matches.loc[~matches.fantrax_period.duplicated(keep=False)].itertuples():
        period = int(row.fantrax_period)
        if period in proven or not truth(row.appeared) or pd.isna(row.started):
            continue
        started = truth(row.started)
        # The period adapter can relabel a merged minute value. Only an
        # independently exact match source is eligible here.
        source = str(row.minutes_source)
        minutes = finite(row.minutes) if "EXACT" in source and "DERIVED" not in source else None
        points = official.get(period)
        match_points = finite(getattr(row, "fantrax_points", None))
        if points is not None and match_points is not None and abs(points - match_points) > .01:
            points = None
        proven[period] = {"official_appearance_points": points, "appearances": 1, "starts": int(started), "substitutes": int(not started),
                          "minutes": minutes, "role": "start" if started else "substitute",
                          "source": "Reconciled single-fixture lineup"}
    if fixture_facts:
        for gw in scope.periods:
            fact = fixture_facts.get((player_id, gw))
            if fact is None:
                continue
            previous = proven.get(gw)
            if previous is None:
                proven[gw] = {**fact, "official_appearance_points": official.get(gw)}
            elif previous["appearances"] == fact["appearances"]:
                previous["fixture_observations"] = fact["fixture_observations"]
                if previous["role"] == "nonappearance" and fact["role"] == "unused_bench":
                    previous["role"] = "unused_bench"
    return proven


def overview_participation(root, player_id, window, *, as_of):
    root = str(Path(root).resolve())
    fixtures, _, periods, status, _, _, _, weekly = _frames(root, _signatures(_paths(root)))
    log, _ = load_research(root)
    scope = resolve_window("2627", WindowSpec.from_label(window), periods, status, fixtures, log, as_of=as_of)
    proven = _period_participation(weekly, log, player_id, scope)
    return summarize_participation(proven, scope.periods)


def summarize_participation(proven, periods):
    if not proven:
        return None
    known = tuple(proven.values())

    def rate(count_field, role):
        compatible = [row for row in known if row["role"] == role and row["minutes"] is not None]
        covered = sum(row[count_field] for row in compatible)
        return {"value": sum(row["minutes"] for row in compatible) / covered if covered else None,
                "covered": covered, "confirmed": sum(row[count_field] for row in known)}

    appeared = [row for row in known if row.get("official_appearance_points") is not None]
    covered_apps = sum(row["appearances"] for row in appeared)
    appearance_points = {"value": sum(row["official_appearance_points"] for row in appeared) / covered_apps
                         if covered_apps else None, "covered": covered_apps}
    scored = [row for row in appeared if row["role"] == "start"]
    scored_starts = sum(row["starts"] for row in scored)
    start_points = {"value": sum(row["official_appearance_points"] for row in scored) / scored_starts
                    if scored_starts else None, "covered": scored_starts}
    return {"appearance_points": appearance_points, "start_points": start_points, "source": " + ".join(sorted({row["source"] for row in known})),
            "covered": len(known), "requested": len(periods),
            "starts": sum(row["starts"] for row in known),
            "appearances": sum(row["appearances"] for row in known),
            "substitutes": sum(row["substitutes"] for row in known),
            "start_minutes": rate("starts", "start"),
            "sub_minutes": rate("substitutes", "substitute")}


def bzzoiro_overview_rate(rows, matched_ids, periods):
    """Single-model display sample. Match/rank eligibility is evaluated elsewhere."""
    from analytics.players.metric_engine import observation_metric

    accepted = rows.fixture_validated.map(truth)
    selected = rows.loc[rows.canonical_match_id.isin(matched_ids)
                        | (accepted & rows.fantrax_period.isin(periods))].copy()
    # Keep unfixed historical selection intact, while requiring an explicit
    # passed fixture gate for any newly introduced provider player-match.
    selected = selected.loc[selected.fixture_validated.isna() | selected.fixture_validated.map(truth)]
    selected["appeared"] = pd.to_numeric(selected.bzzoiro_minutes, errors="coerce").gt(0)
    def measure(field):
        result = observation_metric(selected, field, season="2627", scope_id="overview-bzzoiro",
                                    basis="Per 90", provider="BZZOIRO")
        observed = selected.appeared
        for component in (("xg", "xa") if field == "xgi" else (field,)):
            observed = observed & selected["bzzoiro_" + component].notna()
        provisional = sorted(set(selected.loc[observed & selected.player_snapshot_status.eq("PROVISIONAL"),
                                               "fantrax_period"].dropna().astype(int)))
        return {"value": result.value, "denominator": result.denominator, "status": result.status,
                "coverage": {"observed": result.observed_observations, "expected": result.expected_observations},
                "provisional_periods": provisional}

    return {**measure("xgi"), "components": {field: measure(field) for field in ("xg", "xa")}}



@lru_cache(maxsize=4)
def _bzzoiro_provider_frame(path, revision):
    return pd.read_csv(path, low_memory=False)


def overview_expected_bzzoiro(root, player_id, window, *, as_of):
    root = Path(root).resolve()
    path = root / "data/models/season_2627/provider_player_match_2627.csv"
    if not path.is_file():
        return None
    revision = path.stat()
    rows = _bzzoiro_provider_frame(str(path), (revision.st_mtime_ns, revision.st_size))
    if not {"fixture_validated", "player_snapshot_status"}.issubset(rows):
        return None
    own = rows.loc[rows.fantrax_player_id.astype(str).eq(str(player_id))]
    if not own.fixture_validated.map(truth).any():
        return None
    fixtures, _, periods, status, _, _, _, _ = _frames(str(root), _signatures(_paths(root)))
    log, _ = load_research(root)
    spec = WindowSpec.from_label(window)
    scope = resolve_window("2627", spec, periods, status, fixtures, log, as_of=as_of)
    # A separately validated provider snapshot can enter the expected-stat
    # window once its last fixture is proven finished, without closing Fantrax.
    period_set = set(scope.periods)
    if "period_finished_at" in rows:
        finished = pd.to_datetime(rows.period_finished_at, utc=True, errors="coerce")
        period_set.update(rows.loc[rows.fixture_validated.map(truth)
                                   & finished.le(pd.to_datetime(as_of, utc=True)),
                                   "fantrax_period"].dropna().astype(int))
    selected_periods = sorted(period_set)
    if spec.kind == "last_gws":
        selected_periods = selected_periods[-spec.n:]
    elif spec.kind == "gw":
        selected_periods = [p for p in selected_periods if p == spec.period]
    canonical_appearances = log.loc[log.fantrax_player_id.astype(str).eq(str(player_id))
        & log.appeared.map(truth) & log.fantrax_period.isin(selected_periods), "canonical_match_id"]
    return bzzoiro_overview_rate(own, set(canonical_appearances), selected_periods)


def recent_tiles(root,player_id,n=5,*,season="2627",as_of=None,membership=None):
    now=pd.Timestamp.now(tz="UTC") if as_of is None else pd.to_datetime(as_of,utc=True)
    if season=="2526":
        ids,log,weekly,fixtures,periods,status,provider,last=historical_research_inputs(root)
        if now<last:raise ValueError("Frozen history does not support intraseason point-in-time claims")
        return period_tiles(player_id,weekly,log,fixtures,periods,status,as_of=now,n=n)
    if season!="2627":raise ValueError("Unsupported Overview season")
    root=str(Path(root).resolve());signatures=_signatures(_paths(root))
    fixtures,_,periods,status,history,clubs,identities,weekly=_frames(root,signatures)
    log,_=load_research(root)
    own=log[log.fantrax_player_id.eq(player_id)]
    scope=resolve_window(season,WindowSpec(),periods,status,fixtures,log,as_of=now)
    full=complete_schedule(fixtures,tuple(clubs.canonical_club_id))
    proof=resolve_eligibility(scope,periods,fixtures,own,membership,schedule_complete=full)
    records=period_tiles(player_id,weekly,log,fixtures,periods,status,as_of=now,n=n,eligibility=proof,schedule_complete=full)
    evidence=scoring_period_evidence(player_id,weekly,periods,status,scope,as_of=now)
    names=clubs.set_index('canonical_club_id')
    participation = _period_participation(weekly, log, player_id, scope)
    for record in records:
        player_period = participation.get(record["gameweek"])
        if player_period is not None:
            record["participation_role"] = player_period["role"]
            record["participation_source"] = player_period["source"]
        record['scoring_status']='pending_acquisition' if record['gameweek'] in evidence['pending_periods'] else record['score_status']
        for opponent in record['opponents']:
            if opponent['opponent_id'] in names.index:
                club=names.loc[opponent['opponent_id']]
                opponent.update(opponent_abbreviation=club.abbreviation,opponent_name=club.canonical_name)
    return records


def scoring_context(root,player_id,window='Season',*,as_of=None):
    """Freshness plus a separately labeled existing as-of scope, without ranking it."""
    from analytics.players.metric_engine import evaluate_player
    now=pd.Timestamp.now(tz='UTC') if as_of is None else pd.to_datetime(as_of,utc=True)
    root=str(Path(root).resolve())
    fixtures,_,periods,status,history,clubs,identities,weekly=_frames(root,_signatures(_paths(root)))
    log,_=load_research(root)
    spec=WindowSpec.from_label(window)
    scope=resolve_window('2627',spec,periods,status,fixtures,log,as_of=now)
    context=scoring_period_evidence(player_id,weekly,periods,status,scope,as_of=now)
    context['as_of']=now.isoformat();context['complete_data_context']=None
    # Reuse the approved as-of contract. This never changes the selected scope,
    # excludes an individual missing period, or supplies an alternative ranking.
    candidates=set(context['acquired_periods'])&set(context['finalized_periods'])
    through=max(candidates,default=None)
    if context['missing_score_periods'] and through is not None:
        end=pd.to_datetime(periods.loc[periods.period.eq(through),'period_end'].iloc[0],utc=True)
        cutoff=min(end,now)
        complete_scope=resolve_window('2627',spec,periods,status,fixtures,log,as_of=cutoff)
        if complete_scope.periods!=scope.periods:
            own=log[log.fantrax_player_id.eq(str(player_id))]
            weeks=weekly[weekly.fantrax_player_id.eq(str(player_id))]
            result=evaluate_player(own,weeks,complete_scope,fixtures)['fantasy_points_per_gw']
            if result.value is not None:
                context['complete_data_context']=dict(value=result.value,through_period=through,as_of=cutoff.isoformat(),
                    scope_id=complete_scope.scope_id,scope_label=complete_scope.label,
                    periods=complete_scope.periods,metric_result=result.to_dict(),rank=None,
                    eligibility_authority='verified' if result.status=='complete' else 'qualified')
    return context


def overview_cache_info():return {"frames":_frames.cache_info()._asdict(),"fixtures":_future_cached.cache_info()._asdict()}
