"""Pure starter-only opponent observations; independent of legacy allowed/FDR."""
from dataclasses import dataclass, asdict
import pandas as pd
from analytics.players.metric_contracts import finite
from analytics.players.metric_engine import ghost_tier, EXACT_GHOST
from analytics.players.windows import truth
from analytics.players.performance_trends import individual_foundation

VERSION='starter-allowed-v1'
POSITIONS=('G','D','M','F')
ALIASES={'GK':'G','DEF':'D','MID':'M','FWD':'F'}


@dataclass(frozen=True)
class RankPolicy:
    minimum_matches:int=5
    minimum_starts:int=10
    minimum_coverage:float=.90
    minimum_opponents:int=20


def primary_position(value):
    if pd.isna(value):return None
    first=str(value).upper().replace('/',',').split(',')[0].strip()
    return ALIASES.get(first,first) if ALIASES.get(first,first) in POSITIONS else None


def prepare_starts(log,weekly,fixtures):
    """Cacheable foundation contains every proven start, including excluded ones."""
    data=individual_foundation(log,weekly,fixtures)
    data=data[data.started.map(truth)].copy()
    data['position_group']=data.get('fantrax_position',pd.Series(index=data.index,dtype=object)).map(primary_position)
    data['defending_venue']=data.venue.map({'H':'Away','A':'Home','HOME':'Away','AWAY':'Home'})
    data['ghost_quality']=data.apply(ghost_tier,axis=1)
    data['sample_key']=list(zip(data.fantrax_player_id.astype(str),data.canonical_match_id.astype(str)))
    return data


def opponent_rates(starts,periods,club_ids,*,acquired_periods,venue='All',policy=RankPolicy(),season='2627',scope_id='',scope_label=''):
    if venue not in ('All','Home','Away'):raise ValueError('Invalid defending venue')
    if not isinstance(policy,RankPolicy):raise TypeError('RankPolicy required')
    selected=starts[starts.fantrax_period.isin(periods)]
    if venue!='All':selected=selected[selected.defending_venue.eq(venue)]
    complete_calendar=bool(periods) and set(periods)<=set(acquired_periods)
    rows=[]
    for club in sorted(club_ids):
      for pos in POSITIONS:
        sample=selected[selected.opponent_id.eq(club)&selected.position_group.eq(pos)]
        for metric,column in [('fantasy_points','fantrax_points'),('ghost_points','ghost_points')]:
            valid=sample.individual_safe & pd.to_numeric(sample[column],errors='coerce').notna()
            if metric=='ghost_points':valid &= sample.ghost_quality.isin(EXACT_GHOST)
            usable=sample[valid];expected=len(sample);n=len(usable);matches=sample.canonical_match_id.nunique()
            coverage=n/expected if expected else None
            total=finite(pd.to_numeric(usable[column],errors='coerce').sum(min_count=1))
            reasons=[]
            if not complete_calendar:reasons.append('Incomplete requested calendar acquisition')
            if matches<policy.minimum_matches:reasons.append('Insufficient opponent matches')
            if n<policy.minimum_starts:reasons.append('Insufficient usable opposing starts')
            if coverage is None or coverage<policy.minimum_coverage:reasons.append('Insufficient compatible starter coverage')
            if not sample.individual_safe.all():reasons.append('Unresolved material attribution conflict')
            if sample.defending_venue.isna().any():reasons.append('Unknown canonical venue')
            rows.append(dict(season=season,opponent_id=club,position=pos,metric=metric,venue=venue,
                periods=tuple(periods),acquired_periods=tuple(p for p in periods if p in acquired_periods),
                scope_id=scope_id,scope_label=scope_label,through_period=max((p for p in periods if p in acquired_periods),default=None),
                numerator=total,denominator=n,expected_starts=expected,coverage=coverage,matches=matches,
                value=total/n if total is not None and n else None,complete_requested_calendar=complete_calendar,
                exclusions=[dict(sample_key=r.sample_key,reason=r.individual_exclusion or 'Missing or incompatible scoring/Ghost') for r in sample[~valid].itertuples()],
                sample_keys=list(usable.sample_key),rank=None,rank_sample_eligible=not reasons,rank_reasons=reasons,
                methodology=VERSION,position_method='single_primary_fantrax_position',policy=asdict(policy),predictive=False))
    for pos in POSITIONS:
      for metric in ('fantasy_points','ghost_points'):
        group=[r for r in rows if r['position']==pos and r['metric']==metric]
        eligible=[r for r in group if r['rank_sample_eligible']]
        for row in group:row['eligible_opponents']=len(eligible)
        if len(eligible)<policy.minimum_opponents:
            for row in group:row['rank_reasons'].append('Insufficient eligible opponents')
        else:
            ranks=pd.Series([r['value'] for r in eligible]).rank(method='min',ascending=False)
            for row,rank in zip(eligible,ranks):row['rank']=int(rank)
    return rows
