"""Pure Performance & Trends records. Official scores and legacy APIs are immutable."""
from dataclasses import dataclass
import math
import pandas as pd

from analytics.players.metric_contracts import finite
from analytics.players.metric_engine import evaluate_player, ghost_tier, EXACT_GHOST, minute_tier, observation_metrics
from analytics.players.windows import WindowSpec, resolve_window, truth, completed_periods
from analytics.players.eligibility import resolve_eligibility
from analytics.players.period_tiles import complete_schedule, scoring_period_evidence

VERSION = 'player-trends-v1'
FORM_METRICS = ('fantasy_points_per_start', 'ghost_points_per_start', 'fantasy_points_per_gw',
                'minutes_per_start', 'minutes_per_substitute_appearance', 'starts',
                'substitute_appearances', 'appearances', 'starts_per_team_match')
COUNTS = {'starts', 'substitute_appearances', 'appearances'}
UNDERLYING = ('xg', 'xa', 'xgi', 'key_passes', 'shots_on_target', 'successful_dribbles',
              'tackles_won', 'interceptions', 'clearances', 'aerial_wins', 'saves')
PRESETS = {'G': ('saves', 'clearances'), 'D': ('tackles_won', 'interceptions', 'clearances', 'aerial_wins', 'xgi'),
           'M': ('xgi', 'key_passes', 'successful_dribbles', 'tackles_won', 'interceptions'),
           'F': ('xg', 'xa', 'xgi', 'shots_on_target', 'successful_dribbles')}


@dataclass
class TrendFacts:
    season: str
    log: pd.DataFrame
    weekly: pd.DataFrame
    fixtures: pd.DataFrame
    periods: pd.DataFrame
    status: pd.DataFrame
    provider: pd.DataFrame
    identities: pd.DataFrame
    clubs: pd.DataFrame
    participation: pd.DataFrame
    signature: str = 'injected'


def player_rows(frame, pid):
    return frame[frame.fantrax_player_id.astype(str).str.strip('*').eq(str(pid))].copy()


def scope_for(facts, n, as_of):
    spec = WindowSpec() if n is None else WindowSpec('last_gws', n=n)
    return resolve_window(facts.season, spec, facts.periods, facts.status, facts.fixtures, facts.log,
                          as_of=as_of, completed_match_ids=facts.log.canonical_match_id.unique())


def individual_foundation(log, weekly, fixtures):
    """Quarantine count/identity/orientation conflicts before any individual-score use.

    Does not rewrite frozen inputs or assume that a single observed fixture proves
    a single real fixture. Period counts independently constrain attribution.
    """
    if log.duplicated(['fantrax_player_id', 'canonical_match_id']).any():
        raise ValueError('Duplicate player-match observations')
    if weekly.duplicated(['fantrax_player_id', 'period']).any():
        raise ValueError('Duplicate official player-period')
    if fixtures.match_id.duplicated().any():
        raise ValueError('Duplicate canonical fixtures')
    out = log.copy()
    lookup = weekly.set_index(['fantrax_player_id', 'period']).to_dict('index')
    canonical = fixtures.set_index('match_id').to_dict('index')
    club_period_counts = {}
    for fixture in fixtures.to_dict('records'):
        for club in (fixture.get('home_club_id'), fixture.get('away_club_id')):
            key = (club, fixture.get('fantrax_period'))
            club_period_counts[key] = club_period_counts.get(key, 0) + 1
    conflicts = {}
    for key, group in out.groupby(['fantrax_player_id', 'fantrax_period'], sort=True):
        week = lookup.get(key, {})
        reasons = []
        apps = int(group.appeared.map(truth).sum())
        starts = int(group.started.map(truth).sum())
        for field, observed in (('appearance', apps), ('start', starts)):
            known = finite(week.get(field))
            if known is not None and known != observed:
                reasons.append(f'Official period {field}={known:g}; observed={observed}')
        # A one-row period may carry an aggregate even with a misleading exact label.
        wm = finite(week.get('minutes'))
        if apps == 1 and wm is not None and wm > 130:
            reasons.append('Period minutes incompatible with one match')
        if reasons: conflicts[key] = '; '.join(reasons)
    exclusions = []
    for row in out.to_dict('records'):
        reasons = []
        key = (row['fantrax_player_id'], row['fantrax_period'])
        if key in conflicts: reasons.append(conflicts[key])
        if club_period_counts.get((row.get('club_id'), row.get('fantrax_period')), 0) > 1:
            reasons.append('Multi-fixture club-period lacks independent native match scoring')
        if row.get('attribution_status') != 'EXACT_SINGLE_FIXTURE_PERIOD':
            reasons.append('Individual scoring attribution not proven')
        f = canonical.get(row['canonical_match_id'])
        if not f: reasons.append('Unresolved canonical fixture')
        else:
            home, away = f.get('home_club_id'), f.get('away_club_id')
            club, opponent = row.get('club_id'), row.get('opponent_id')
            if not ((club == home and opponent == away) or (club == away and opponent == home)):
                reasons.append('Canonical club/opponent orientation conflict')
            expected_venue = 'H' if club == home else 'A'
            venue = str(row.get('venue', '')).upper().replace('HOME', 'H').replace('AWAY', 'A')
            if venue != expected_venue: reasons.append('Canonical venue conflict')
            if finite(f.get('fantrax_period')) != finite(row.get('fantrax_period')):
                reasons.append('Canonical period conflict')
        if row.get('attribution_status') != 'EXACT_SINGLE_FIXTURE_PERIOD':
            reasons.append('Individual score attribution unproven')
        exclusions.append('; '.join(reasons))
    out['individual_exclusion'] = exclusions
    out['individual_safe'] = out.individual_exclusion.eq('')
    out['ghost_tier'] = out.apply(ghost_tier, axis=1)
    return out


def context(facts, pid, scope, as_of, membership=None):
    own = player_rows(facts.log, pid)
    proof = resolve_eligibility(scope, facts.periods, facts.fixtures, own, membership,
                               schedule_complete=complete_schedule(facts.fixtures, tuple(facts.clubs.canonical_club_id)))
    if facts.season == '2526':
        selected = tuple(scope.periods)
        observed = player_rows(facts.weekly, pid)
        available = tuple(p for p in selected if observed.loc[observed.period.eq(p), 'fantasy_points'].notna().any())
        evidence = dict(acquired_periods=selected, finalized_periods=selected, observed_periods=available,
                        missing_score_periods=tuple(p for p in selected if p not in available),
                        latest_acquired=max(selected, default=None), latest_finalized=max(selected, default=None))
    else:
        evidence = scoring_period_evidence(pid, facts.weekly, facts.periods, facts.status, scope, as_of=as_of)
    acquired = tuple(p for p in scope.periods if p in evidence['acquired_periods'])
    selected_log = own[own.canonical_match_id.isin(scope.match_ids)]
    count_conflicts = individual_foundation(selected_log, player_rows(facts.weekly, pid), facts.fixtures)
    known_participation = bool(len(selected_log)) and selected_log.appeared.notna().all() and selected_log.started.notna().all()
    week_lookup=player_rows(facts.weekly,pid).set_index('period').to_dict('index')
    count_evidence_complete=bool(scope.periods) and all(
        finite(week_lookup.get(p,{}).get('appearance')) is not None and finite(week_lookup.get(p,{}).get('start')) is not None
        for p in scope.periods)
    return dict(season=facts.season, player_id=str(pid), scope_id=scope.scope_id, scope_label=scope.label,
                requested_periods=tuple(scope.periods), resolved_periods=tuple(scope.periods),
                acquired_periods=acquired, latest_acquired_scoring_period=evidence['latest_acquired'],
                latest_finalized_scoring_period=evidence['latest_finalized'],
                calendar_completed_periods=completed_periods(facts.periods, facts.status, as_of),
                calendar_complete=True, requested_window_satisfied=scope.spec.n is None or len(scope.periods) == scope.spec.n,
                scoring_complete=not evidence['missing_score_periods'] and bool(scope.periods),
                acquisition_complete=acquired == tuple(scope.periods) and bool(scope.periods),
                relevant_observation_complete=bool(len(selected_log)) and count_conflicts.individual_safe.all(),
                participation_complete=acquired == tuple(scope.periods) and known_participation and count_evidence_complete and count_conflicts.individual_safe.all(),
                eligibility_authority=proof.authority, eligibility_reason=proof.reason,
                source_signature=facts.signature, methodology_version=VERSION,
                as_of=pd.to_datetime(as_of, utc=True).isoformat()), proof


def difference(recent, season, *, complete, count=False, featured=False, eligibility=True):
    r, s = recent, season
    reasons = []
    compatible = (r.metric_id == s.metric_id and r.semantic_version == s.semantic_version
                  and r.methodology_version == s.methodology_version and r.season == s.season
                  and r.denominator_unit == s.denominator_unit and r.source == s.source
                  and r.exactness == s.exactness)
    if count: reasons.append('Count context only; unequal-window counts are not subtracted')
    if not compatible: reasons.append('Incompatible definitions, provider, quality or scoring semantics')
    if not eligibility: reasons.append('Verified opportunity denominators required')
    observed = r.value - s.value if not count and compatible and eligibility and r.value is not None and s.value is not None else None
    if observed is None and not reasons: reasons.append(r.reason or s.reason or 'Unavailable rate')
    partial = r.status != 'complete' or s.status != 'complete'
    small = not featured
    qualifications = []
    if not complete: qualifications.append('incomplete_period_observed_difference')
    if small: qualifications.append('small_sample_observed_difference')
    if partial or r.exactness == 'estimated': qualifications.append('estimated_or_partial_evidence')
    valid_complete = observed is not None and complete and not partial
    return dict(observed_difference=observed, comparable_difference=observed if valid_complete else None,
                status='unavailable_or_incompatible' if observed is None else 'complete_comparable_difference' if valid_complete and featured else qualifications[0] if qualifications else 'complete_comparable_difference',
                qualifications=qualifications, featured_eligible=bool(valid_complete and featured and r.exactness != 'estimated'),
                reasons=reasons, unit='percentage_points' if r.metric_id == 'starts_per_team_match' else r.denominator_unit)


def recent_form(facts, pid, n=5, *, as_of, membership=None):
    if n not in (3, 5, 10): raise ValueError('Recent horizon must be 3, 5 or 10')
    own, weeks = player_rows(facts.log, pid), player_rows(facts.weekly, pid)
    scopes = [scope_for(facts, k, as_of) for k in (n, None)]
    contexts = [context(facts, pid, scope, as_of, membership) for scope in scopes]
    metrics = [evaluate_player(own, weeks, scope, facts.fixtures, eligibility=proof.frame() if proof.authority == 'verified' else None,
                              eligible_periods=proof.periods) for scope, (_, proof) in zip(scopes, contexts)]
    r, s = metrics
    records = []
    for key in FORM_METRICS:
        verified = all(c['eligibility_authority'] == 'verified' for c, _ in contexts)
        count = key in COUNTS
        starts = key in ('fantasy_points_per_start', 'ghost_points_per_start', 'minutes_per_start')
        featured = all((m['starts'].value or 0) >= 5 for m in metrics) if starts else all((m[key].denominator or 0) >= 5 for m in metrics)
        diff = difference(r[key], s[key], complete=all(c['acquisition_complete'] and c['scoring_complete'] for c, _ in contexts),
                          count=count, featured=featured, eligibility=verified if key == 'starts_per_team_match' else True)
        recent_payload,season_payload=r[key].to_dict(),s[key].to_dict()
        qualified_opportunity_evidence=None
        if key=='starts_per_team_match' and not verified:
            qualified_opportunity_evidence=dict(recent=recent_payload.copy(),season=season_payload.copy())
            for payload in (recent_payload,season_payload):
                payload.update(value=None,status='qualified',reason='Verified registration/opportunity denominators required')
        records.append(dict(metric=key,recent=recent_payload,season=season_payload,
            qualified_opportunity_evidence=qualified_opportunity_evidence,**diff))
    return dict(context=contexts[0][0], season_context=contexts[1][0], metrics=records)


def playing_time_periods(facts, pid, scope, *, as_of, membership=None):
    ctx, proof = context(facts, pid, scope, as_of, membership)
    own = player_rows(facts.participation, pid)
    appearances = player_rows(facts.log, pid)
    # Participation contains unused subs; research observations provide stronger
    # minutes only after independent count reconciliation.
    if own.empty: own = appearances.copy()
    elif not appearances.empty:
        own = pd.concat([appearances, own[~own.canonical_match_id.isin(appearances.canonical_match_id)]], ignore_index=True)
    safe = individual_foundation(appearances, player_rows(facts.weekly, pid), facts.fixtures)
    bad = set(safe.loc[~safe.individual_safe, 'canonical_match_id'])
    names = facts.clubs.set_index('canonical_club_id').abbreviation.to_dict()
    result = []
    for period in scope.periods:
        part = own[own.fantrax_period.eq(period)]
        candidates = facts.fixtures[facts.fixtures.match_id.isin(proof.match_ids or ()) & facts.fixtures.fantrax_period.eq(period)] if proof.authority == 'verified' else facts.fixtures[facts.fixtures.match_id.isin(part.canonical_match_id)]
        children = []
        for game in candidates.sort_values('match_id').to_dict('records'):
            rows = part[part.canonical_match_id.eq(game['match_id'])]
            if len(rows) > 1: raise ValueError('Duplicate playing-time observation')
            row = rows.iloc[0].to_dict() if len(rows) else {}
            club = row.get('club_id')
            if club is None and proof.authority == 'verified':
                kickoff = pd.to_datetime(game['kickoff_time'], utc=True)
                interval = proof.frame(); valid = interval[pd.to_datetime(interval.eligible_from, utc=True).le(kickoff) & (pd.to_datetime(interval.eligible_to, utc=True).isna() | pd.to_datetime(interval.eligible_to, utc=True).ge(kickoff))]
                club = valid.club_id.iloc[0] if len(valid) == 1 else None
            opponent = game['away_club_id'] if club == game['home_club_id'] else game['home_club_id'] if club == game['away_club_id'] else None
            appeared, started = row.get('appeared'), row.get('started')
            known = bool(row) and pd.notna(appeared) and pd.notna(started)
            unused = truth(row.get('unused_substitute'))
            role = 'unused_sub' if unused else 'starter' if truth(started) else 'substitute' if truth(appeared) and known else 'DNP' if known and not truth(appeared) else 'unknown'
            minutes = finite(row.get('minutes')) if game['match_id'] not in bad else None
            source = str(row.get('minutes_source', 'MISSING'))
            if role in ('unused_sub','DNP') and minutes is None and game['match_id'] not in bad:
                minutes=0.;source='VALIDATED_NONAPPEARANCE'
            children.append(dict(canonical_match_id=game['match_id'], opponent_id=opponent,
                opponent_abbreviation=names.get(opponent), home_away='H' if club == game['home_club_id'] else 'A' if club == game['away_club_id'] else None,
                role=role, starter=truth(started) if known else None, substitute_appearance=role == 'substitute',
                unused_substitute=unused, confirmed_nonappearance=known and not truth(appeared),
                minutes=minutes, minute_source=source, minute_exactness=minute_tier([source]),
                participation_complete=known, acquisition_status='observed' if row else 'unknown',
                conflict=game['match_id'] in bad, historical_difficulty=None, historical_difficulty_color='gray'))
        blank = proof.authority == 'verified' and not children and period in (proof.periods or ())
        all_minutes = bool(children) and all(c['minutes'] is not None and c['minute_exactness'] != 'unverified' and not c['conflict'] for c in children)
        qualities = {c['minute_exactness'] for c in children}
        all_minutes &= len(qualities) == 1
        complete = bool(children) and all(c['participation_complete'] and not c['conflict'] for c in children) and period in ctx['acquired_periods']
        result.append(dict(gameweek=int(period), fixtures=children,
            status='blank' if blank else 'pending' if period not in ctx['acquired_periods'] and not children else 'unknown' if not children else 'mixed' if len({c['role'] for c in children}) > 1 else children[0]['role'],
            minutes=sum(c['minutes'] for c in children) if all_minutes else 0. if blank else None,
            minute_exactness=next(iter(qualities)) if all_minutes else 'unavailable',
            participation_complete=complete or blank, acquisition_status='acquired' if period in ctx['acquired_periods'] else 'pending',
            fixture_set_complete=proof.authority == 'verified', official_scoring_independent=True))
    return dict(context=ctx, periods=result)


def scoring_periods(facts, pid, *, as_of, show_estimated=False, membership=None):
    scope = scope_for(facts, None, as_of)
    ctx, _ = context(facts, pid, scope, as_of, membership)
    own, weekly = player_rows(facts.log, pid), player_rows(facts.weekly, pid)
    if weekly.period.duplicated().any(): raise ValueError('Duplicate official player-period')
    weeks = weekly.set_index('period').to_dict('index')
    foundation = individual_foundation(own, weekly, facts.fixtures)
    playing = playing_time_periods(facts, pid, scope, as_of=as_of, membership=membership)
    rows = []
    for tile in playing['periods']:
        period = tile['gameweek']; total = finite(weeks.get(period, {}).get('fantasy_points'))
        sample = foundation[foundation.fantrax_period.eq(period) & foundation.appeared.map(truth)]
        values = [finite(v) for v in sample.ghost_points]
        tiers = set(sample.ghost_tier)
        complete = bool(values) and all(v is not None for v in values) and sample.individual_safe.all()
        ghost = sum(values) if complete else None
        quality = 'exact' if complete and tiers <= EXACT_GHOST else 'frozen_historical' if complete and tiers == {'frozen_historical'} else 'estimated' if complete and tiers <= EXACT_GHOST | {'estimated'} else 'unavailable'
        # A sourced frozen period Ghost can be used as a period fact even when
        # individual match attribution is quarantined. It is never current exact.
        if facts.season == '2526':
            ghost = finite(weeks.get(period, {}).get('ghost_points'))
            quality = 'frozen_historical' if ghost is not None else 'unavailable'
        residual = total - ghost if total is not None and ghost is not None else None
        if residual is not None and not math.isclose(ghost + residual, total, abs_tol=1e-8):
            raise ValueError('Ghost component conservation failure')
        split = 'exact_split' if quality == 'exact' else 'estimated_split' if quality == 'estimated' and show_estimated else 'total_only'
        state = 'missing_pending' if total is None else 'known_official_zero' if total == 0 else split
        rows.append(dict(**tile, official_total=total, net_total=total, exact_ghost=ghost if quality == 'exact' else None,
            estimated_ghost=ghost if quality == 'estimated' else None, frozen_ghost=ghost if quality == 'frozen_historical' else None,
            non_ghost_residual=residual, ghost_quality=quality, ghost_complete=ghost is not None,
            official_scoring_available=total is not None, presentation_state=state,
            optional_estimated_presentation='estimated_split' if total is not None and quality == 'estimated' else None,
            component_split_enabled=total is not None and (quality == 'exact' or (quality == 'estimated' and show_estimated)),
            total_only_value=total if not (quality == 'exact' or quality == 'estimated' and show_estimated) else None))
    rolling = {}
    for n in (3, 5, 10):
        points = []
        for i in range(len(rows)):
            sample = rows[max(0, i-n+1):i+1]
            valid = len(sample) == n and all(r['official_total'] is not None and r['gameweek'] in ctx['acquired_periods'] for r in sample)
            points.append(dict(gameweek=rows[i]['gameweek'], observed_average=sum(r['official_total'] for r in sample)/n if valid else None,
                value=sum(r['official_total'] for r in sample)/n if valid and ctx['eligibility_authority'] == 'verified' else None,
                denominator=n, eligibility_authority=ctx['eligibility_authority'], status='complete' if valid and ctx['eligibility_authority'] == 'verified' else 'qualified_eligibility' if valid else 'incomplete_window'))
        rolling[n] = points
    metrics = evaluate_player(own, weekly, scope, facts.fixtures)
    acquired = [r for r in rows if r['official_total'] is not None and r['gameweek'] in ctx['acquired_periods']]
    return dict(context=ctx, periods=rows, rolling=rolling, season_average=metrics['fantasy_points_per_gw'].to_dict(),
        acquired_through_reference=dict(value=sum(r['official_total'] for r in acquired)/len(acquired), periods=tuple(r['gameweek'] for r in acquired),
            through_period=acquired[-1]['gameweek'], status='qualified_observed_periods', eligibility_authority=ctx['eligibility_authority'], rank=None) if acquired else None)


def start_distribution(facts, pid, *, as_of, field='fantasy_points', include_estimated=False):
    if field not in ('fantasy_points', 'ghost_points'): raise ValueError('Unknown distribution metric')
    scope = scope_for(facts, None, as_of); ctx, _ = context(facts, pid, scope, as_of)
    own = player_rows(facts.log, pid)
    own = own[own.canonical_match_id.isin(scope.match_ids)]
    foundation = individual_foundation(own, player_rows(facts.weekly, pid), facts.fixtures)
    starts = foundation[foundation.started.map(truth)]
    samples, excluded = [], []
    for row in starts.to_dict('records'):
        reasons = [row['individual_exclusion']] if row['individual_exclusion'] else []
        value = finite(row.get('fantrax_points' if field == 'fantasy_points' else 'ghost_points'))
        if value is None: reasons.append('Missing individual start score')
        if field == 'ghost_points' and row['ghost_tier'] not in EXACT_GHOST:
            if not (include_estimated and row['ghost_tier'] == 'estimated'): reasons.append('Not exact compatible Ghost')
        item = dict(player_id=str(pid), canonical_match_id=row['canonical_match_id'], gameweek=int(row['fantrax_period']),
                    value=value, quality=row['ghost_tier'] if field == 'ghost_points' else 'official_fantrax')
        (excluded if reasons else samples).append(dict(**item, reasons=reasons))
    n = len(samples); values = pd.Series([s['value'] for s in samples], dtype=float)
    covered = bool(n) and not excluded
    # Whole-period counts can reveal starts absent from the match sample.
    expected = sum(max(len(g), finite(player_rows(facts.weekly, pid).set_index('period').to_dict('index').get(period, {}).get('start')) or 0)
                   for period, g in starts.groupby('fantrax_period'))
    for period in scope.periods:
        if period not in set(starts.fantrax_period):
            known = player_rows(facts.weekly, pid).set_index('period').to_dict('index').get(period, {}).get('start')
            expected += finite(known) or 0
    covered &= expected == n
    def stat(minimum, fn): return float(fn(values)) if covered and n >= minimum else None
    return dict(context=ctx, metric=field, sample_basis='exact' if not include_estimated else 'estimated_opt_in',
        expected_starts=int(expected), usable_starts=n, observed_sample_complete=bool(covered),
        requested_scope_complete=bool(covered and ctx['acquisition_complete']), samples=samples, exclusions=excluded,
        mean=stat(1, lambda x:x.mean()), median=stat(3, lambda x:x.median()),
        p10=stat(10, lambda x:x.quantile(.1, interpolation='linear')), p90=stat(10, lambda x:x.quantile(.9, interpolation='linear')),
        hit_rates=[dict(threshold=t, numerator=int(values.ge(t).sum()), denominator=n,
            percentage=float(values.ge(t).mean()*100) if covered and n >= 5 else None) for t in (10, 15, 20)],
        reasons=[] if covered else ['Incomplete or conflicting individual starter coverage'], ranked=False, predictive=False)


def underlying_comparison(facts, pid, n=5, *, as_of, provider='BZZOIRO', position=None):
    if provider not in ('BZZOIRO', 'UNDERSTAT'): raise ValueError('Explicit provider required')
    own = player_rows(facts.log, pid); pm = player_rows(facts.provider, pid)
    scopes = [scope_for(facts, k, as_of) for k in (n, None)]
    contexts = [context(facts, pid, scope, as_of)[0] for scope in scopes]
    metrics = []
    for scope in scopes:
        native = own[own.canonical_match_id.isin(scope.match_ids)]
        # Left join onto known appearances: absent provider rows remain expected.
        # Provider products retain both registry and FTX canonical aliases.
        # An exact common Fantrax ID plus canonical fixture proves identity;
        # requiring identical alias strings would discard valid Understat rows.
        keys = ['canonical_match_id', 'fantrax_player_id']
        if pm.duplicated(keys).any(): raise ValueError('Duplicate provider observations')
        extra = [c for c in pm if c.startswith(provider.lower()+'_')]
        paired = native[keys + ['appeared', 'started']].merge(pm[keys+extra], on=keys, how='left', validate='one_to_one')
        expected = observation_metrics(paired, ('xg','xa','xgi'), season=facts.season, scope_id=scope.scope_id, bases=('Per 90',), provider=provider)
        counts = observation_metrics(native, tuple(f for f in UNDERLYING if f not in ('xg','xa','xgi')), season=facts.season, scope_id=scope.scope_id, bases=('Per 90',))
        metrics.append({field:(expected if field in ('xg','xa','xgi') else counts)[(field,'Per 90')] for field in UNDERLYING})
    records=[]
    for field in UNDERLYING:
        r,s=metrics[0][field],metrics[1][field]
        featured=all((v.denominator or 0)>=450 and v.observed_observations>=5 for v in (r,s))
        delta=difference(r,s,complete=all(c['acquisition_complete'] for c in contexts),featured=featured)
        records.append(dict(metric=field, provider=provider if field in ('xg','xa','xgi') else r.source,
            recent=r.to_dict(),season=s.to_dict(),**delta))
    return dict(context=contexts[0],season_context=contexts[1],provider=provider,position=position,
                preset=PRESETS.get(position,()),metrics=records)


def xgi_trend(facts,pid,*,as_of,provider='BZZOIRO'):
    scope=scope_for(facts,None,as_of); own=player_rows(facts.log,pid); pm=player_rows(facts.provider,pid)
    rows=[]
    for period in scope.periods:
        native=own[own.fantrax_period.eq(period)]; keys=['canonical_match_id','fantrax_player_id']
        columns=[provider.lower()+'_'+f for f in ('xg','xa','minutes')]
        paired=native[keys+['appeared','started']].merge(pm.reindex(columns=keys+columns),on=keys,how='left',validate='one_to_one')
        metric=observation_metrics(paired,('xgi',),season=facts.season,scope_id=scope.scope_id,bases=('Per 90',),provider=provider)[('xgi','Per 90')]
        rows.append(dict(gameweek=int(period),**metric.to_dict()))
    rolling={}
    for n in (3,5,10):
        rolling[n]=[]
        for i,row in enumerate(rows):
            part=rows[max(0,i-n+1):i+1];valid=len(part)==n and all(p['status']=='complete' and p['value'] is not None for p in part)
            minutes=sum(p['denominator'] or 0 for p in part)
            rolling[n].append(dict(gameweek=row['gameweek'],value=90*sum(p['numerator'] for p in part)/minutes if valid and minutes>0 else None,
                compatible_minutes=minutes if valid else None,provider=provider))
    return dict(context=context(facts,pid,scope,as_of)[0],provider=provider,periods=rows,rolling=rolling)
