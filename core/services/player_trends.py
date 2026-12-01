"""Read-only, bounded in-memory Performance & Trends orchestration. No UI or refresh."""
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import pandas as pd
from analytics.players.performance_trends import (TrendFacts,VERSION,scope_for,context,recent_form,
    playing_time_periods,scoring_periods,start_distribution,underlying_comparison,xgi_trend)
from analytics.players.period_reconciliation import reconcile_periods
from analytics.players.windows import truth
from analytics.teams.starter_allowed import prepare_starts,opponent_rates,RankPolicy
from core.services.player_period_research import load_research
from core.services.player_period_points import period_points_signature, resolve_period_points
from core.services.player_trends_quality import trends_data_quality
from core.services.player_comparison import historical_research_inputs,source_paths,_native_frame
from core.services.player_overview import _paths as overview_paths,_frames as overview_frames,_signatures as overview_signatures,_clock,fixture_tiles

_PROVIDER_MATCH = Path("data/models/season_2627/provider_player_match_2627.csv")
_SUPPLEMENTAL_MATCH = Path("data/models/season_2627/advanced/supplemental_player_match_2627.csv")


def _source_entry(path, *, optional=False):
    try:
        stat = path.stat()
    except FileNotFoundError:
        if not optional:
            raise
        return str(path), None, None
    return str(path), stat.st_mtime_ns, stat.st_size


def _optional_match_frame(path, empty):
    try:
        frame = pd.read_csv(path, low_memory=False)
    except FileNotFoundError:
        empty.attrs["input_present"] = False
        return empty
    frame.attrs["input_present"] = True
    return frame


def source_signature(root,season='2627'):
    root=Path(root)
    paths=source_paths(root,season)
    if season=='2627':paths=(*paths,*overview_paths(root),root/'data/models/season_2627/player_match_participation_2627.csv')
    codes=(Path(__file__),Path(__file__).parents[2]/'analytics/players/performance_trends.py',
        Path(__file__).parents[2]/'analytics/teams/starter_allowed.py',Path(__file__).parents[2]/'analytics/players/metric_engine.py',
        Path(__file__).parents[2]/'analytics/players/eligibility.py',Path(__file__).parents[2]/'analytics/players/windows.py',
        Path(__file__).parents[2]/'core/services/player_comparison.py',Path(__file__).parents[2]/'core/services/player_period_research.py',
        Path(__file__).parents[2]/'analytics/players/period_reconciliation.py',Path(__file__).parents[2]/'core/services/player_overview.py',
        Path(__file__).parents[2]/'analytics/players/period_tiles.py',Path(__file__).parents[2]/'analytics/teams/schedule_sync.py',
        Path(__file__).parents[2]/'core/services/player_trends_quality.py')
    rules=(root/'config/fantrax_scoring_2627.json',) if season=='2627' else ()
    optional = {root / _PROVIDER_MATCH, root / _SUPPLEMENTAL_MATCH} if season == '2627' else set()
    entries = tuple(_source_entry(p, optional=p in optional) for p in dict.fromkeys((*paths,*codes,*rules)))
    scoring_inputs = period_points_signature(root) if season == '2627' else ()
    return hashlib.sha256(json.dumps((VERSION,entries,scoring_inputs)).encode()).hexdigest()


@lru_cache(maxsize=4)
def _facts(root,season,signature):
    root=Path(root)
    if season=='2526':
        ids,log,weekly,fixtures,periods,status,provider,last=historical_research_inputs(root)
        # Acquisition here means frozen snapshot availability, not reconstructed
        # contemporaneous export receipts or precise historical period boundaries.
        status=status.assign(status='ACQUIRED',validation_status='valid',row_count=1)
        clubs=pd.DataFrame({'canonical_club_id':sorted(set(fixtures.home_club_id)|set(fixtures.away_club_id))})
        clubs['abbreviation']=clubs.canonical_club_id
        return TrendFacts(season,log,weekly,fixtures,periods,status,provider,ids,clubs,log,signature)
    if season!='2627':raise ValueError('Unsupported season')
    matches,fixtures,periods,status,history,clubs,ids,weekly=overview_frames(str(root),overview_signatures(overview_paths(root)))
    log,_=load_research(root)
    supplemental = _optional_match_frame(root / _SUPPLEMENTAL_MATCH, pd.DataFrame())
    log=_native_frame(log,supplemental)
    log.attrs["supplemental_input_present"] = supplemental.attrs["input_present"]
    provider = _optional_match_frame(
        root / _PROVIDER_MATCH, log[["canonical_match_id", "fantrax_player_id"]].iloc[:0],
    )
    participation=pd.read_csv(root/'data/models/season_2627/player_match_participation_2627.csv',low_memory=False)
    source_matches=pd.read_csv(root/'data/models/season_2627/advanced/whoscored_match_2627.csv')
    participation=reconcile_periods(participation,source_matches,matches,periods,history)
    return TrendFacts(season,log,weekly,matches,periods,status,provider,ids,clubs,participation,signature)


def load_trend_facts(root,season='2627'):
    root=str(Path(root).resolve())
    return _facts(root,season,source_signature(root,season))


@lru_cache(maxsize=4)
def _opponent_foundation(root,season,signature):
    f=_facts(root,season,signature)
    return prepare_starts(f.log,f.weekly,f.fixtures)


@lru_cache(maxsize=128)
def _opponents(root,season,signature,cutoff,n,venue,policy):
    f=_facts(root,season,signature);scope=scope_for(f,n,cutoff)
    status=f.status
    valid=status.status.eq('ACQUIRED') & status.validation_status.eq('valid') & pd.to_numeric(status.row_count,errors='coerce').gt(0)
    valid &= pd.to_datetime(status.retrieved_at,utc=True).le(pd.to_datetime(cutoff,utc=True))
    acquired=tuple(status.loc[valid,'period'].astype(int))
    rows=opponent_rates(_opponent_foundation(root,season,signature),scope.periods,tuple(f.clubs.canonical_club_id),
        acquired_periods=acquired,venue=venue,policy=policy,season=season,scope_id=scope.scope_id,scope_label=scope.label)
    known=status[pd.to_datetime(status.retrieved_at,utc=True).le(pd.to_datetime(cutoff,utc=True))]
    finalized=known.loc[known.finalized.map(truth),'period']
    for row in rows:
        row.update(requested_periods=scope.periods,resolved_periods=scope.periods,
            latest_acquired_scoring_period=max(acquired,default=None),latest_finalized_scoring_period=int(finalized.max()) if len(finalized) else None,
            calendar_completion=True,participation_completeness='known_starts_only',relevant_observation_complete=row['coverage']==1.,
            source_signature=signature,as_of=cutoff)
    return rows


def _resolve(root,season,as_of):
    root=str(Path(root).resolve());signature=source_signature(root,season);facts=_facts(root,season,signature)
    now=pd.Timestamp.now(tz='UTC') if as_of is None else pd.to_datetime(as_of,utc=True)
    if season=='2526':
        last=pd.to_datetime(facts.periods.period_end,utc=True).max()
        if now<last:raise ValueError('Frozen history cannot support intraseason point-in-time claims')
        cutoff=now.floor('D').isoformat()
    else:cutoff=_clock(facts.periods,facts.status,facts.fixtures,now)
    return root,signature,cutoff


def opponent_query(root,*,season='2627',n=None,venue='All',as_of=None,policy=RankPolicy()):
    if n not in (None,3,5,10):raise ValueError('Invalid opponent window')
    root,sig,cutoff=_resolve(root,season,as_of)
    return deepcopy(_opponents(root,season,sig,cutoff,n,venue,policy))


def matchup_rows(root,facts,pid,*,as_of,n=5,position=None,opponent_n=None,venue='All',policy=RankPolicy()):
    if facts.season!='2627':return {'available':False,'reason':'Upcoming fixtures are current-season context','rows':[]}
    upcoming=fixture_tiles(root,pid,n=n,as_of=as_of)
    observations=opponent_query(root,as_of=as_of,n=opponent_n,venue=venue,policy=policy)
    lookup={(r['opponent_id'],r['position'],r['metric']):r for r in observations}
    rows=[]
    for bucket in upcoming['buckets']:
      for fixture in bucket['fixtures']:
        rows.append(dict(gameweek=bucket['gameweek'],fixture=fixture,position=position,opponent_window='Season' if opponent_n is None else f'Last {opponent_n}',
            venue_scope=venue,fantasy_allowed=lookup.get((fixture['opponent_id'],position,'fantasy_points')),
            ghost_allowed=lookup.get((fixture['opponent_id'],position,'ghost_points')),projections=None))
    return dict(available=True,fixture_context={k:v for k,v in upcoming.items() if k!='buckets'},rows=rows)


@lru_cache(maxsize=128)
def _season_records(root,season,signature,cutoff,pid,provider):
    f=_facts(root,season,signature)
    scoring = scoring_periods(f,pid,as_of=cutoff)
    if season == '2627':
        scoring = resolve_period_points(root,f,pid,cutoff,scoring)
    return dict(scoring_periods=scoring,start_distribution={
        'fantasy_points':start_distribution(f,pid,as_of=cutoff),'ghost_points':start_distribution(f,pid,as_of=cutoff,field='ghost_points'),
        'estimated_ghost':start_distribution(f,pid,as_of=cutoff,field='ghost_points',include_estimated=True)},
        xgi_trend=xgi_trend(f,pid,as_of=cutoff,provider=provider))


@lru_cache(maxsize=128)
def _recent_records(root,season,signature,cutoff,pid,n,provider,position):
    f=_facts(root,season,signature)
    scope=scope_for(f,n,cutoff)
    return dict(recent_form=recent_form(f,pid,n,as_of=cutoff),playing_time_periods=playing_time_periods(f,pid,scope,as_of=cutoff),
        underlying_comparison=underlying_comparison(f,pid,n,as_of=cutoff,provider=provider,position=position))


@lru_cache(maxsize=128)
def _records(root,season,signature,cutoff,pid,n,provider,position,horizon,opponent_n,venue):
    f=_facts(root,season,signature)
    from analytics.players.research_comparison import identities_from_frame
    own_identity=f.identities[f.identities.fantrax_player_id.astype(str).str.strip('*').eq(pid)]
    ids={r.player_id:r for r in identities_from_frame(own_identity)}
    identity=ids.get(pid)
    selected=position or (identity.default_position if identity else None)
    eligible=identity is not None and selected in identity.positions
    result=dict(season=season,player_id=pid,source_signature=signature,methodology_version=VERSION,
        **_season_records(root,season,signature,cutoff,pid,provider),
        **_recent_records(root,season,signature,cutoff,pid,n,provider,selected if eligible else None),
        matchup_rows=matchup_rows(root,f,pid,as_of=cutoff,n=horizon,position=selected if eligible else None,opponent_n=opponent_n,venue=venue),
        position=selected,position_eligible=eligible,position_reason='' if eligible else 'Selected position outside verified Fantrax eligibility')
    result["data_quality"] = trends_data_quality(root, f, pid, cutoff, result)
    return result


def performance_records(root,player_id,*,season='2627',recent=5,provider='BZZOIRO',position=None,horizon=5,opponent_recent=None,venue='All',as_of=None):
    if recent not in (3,5,10) or horizon not in (5,8,10):raise ValueError('Invalid independent horizon')
    root,sig,cutoff=_resolve(root,season,as_of)
    return deepcopy(_records(root,season,sig,cutoff,str(player_id),recent,provider,position,horizon,opponent_recent,venue))


def trends_cache_info():
    return {name:fn.cache_info()._asdict() for name,fn in [('facts',_facts),('opponent_foundation',_opponent_foundation),('opponents',_opponents),('season',_season_records),('recent',_recent_records),('records',_records)]}
