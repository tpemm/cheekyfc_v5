"""Read-only Overview period adapters. No tactical events or acquisition imports."""
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import pandas as pd
from analytics.players.period_tiles import period_tiles,upcoming_tiles,current_club,complete_schedule,scoring_period_evidence
from analytics.players.windows import resolve_window,WindowSpec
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
    club,identity_source=current_club(player_id,identities,clubs)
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
    for record in records:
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
