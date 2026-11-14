"""Reconcile schedules; default preview is read-only and cache-only.

--fresh explicitly acquires schedule calendars (not event/player data).
--apply commits validated canonical schedules/history; disputes retain old kickoffs.
"""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path
import pandas as pd
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from analytics.teams.schedule_sync import reconcile, acquisition_readiness
from analytics.teams.fixtures import build_team_fixtures
from integrations.schedule_sources import acquire_schedules, payload_observations
from integrations.whoscored.live_refresh import build_live_manifest
from integrations.whoscored.workflows import atomic_csv, atomic_json
from fantrax.live.understat_live import scoring_periods_from_league


def synchronize(root, *, fresh=False, apply=False, now=None, acquisition=acquire_schedules):
    now=now or pd.Timestamp.now(tz='UTC').isoformat()
    model=root/'data/models/season_2627';reference=root/'data/reference'
    quality=root/'data/quality/season_2627';report_path=quality/'schedule_sync_latest.json'
    if apply or fresh:
        from core.services.machine_role import require_commissioner_writer
        require_commissioner_writer('fixture schedule synchronization')
    try:
        fixtures=pd.read_csv(model/'team_matches_2627.csv')
        manifest=pd.read_csv(reference/'whoscored_season_manifest_2627.csv')
        if 'whoscored_match_id' in fixtures:
            mapped=fixtures.match_id.map(manifest.set_index('canonical_match_id').whoscored_match_id)
            old=pd.to_numeric(fixtures.whoscored_match_id,errors='coerce');new=pd.to_numeric(mapped,errors='coerce')
            if (old.notna() & (new.isna() | old.ne(new))).any():
                raise ValueError('PROVIDER_REMAP_REQUIRED: foundation and manifest identities differ')
        fixtures=fixtures.drop(columns=['canonical_match_id','whoscored_match_id'],errors='ignore').merge(manifest[['canonical_match_id','whoscored_match_id']],left_on='match_id',right_on='canonical_match_id',how='left',validate='one_to_one')
        periods=scoring_periods_from_league(json.loads((root/'data/raw/fantrax/2627/league/league_metadata_2627_latest.json').read_text()))
        observations,source_report=acquisition(root,fresh=fresh,now=now)
        # Reviewed official evidence enters the same reconciliation/audit rules.
        # Its original observation time is retained; it never becomes fresh again.
        import hashlib
        for evidence in sorted((root/'data/raw/schedules/2627/official').glob('*.json')):
            item=json.loads(evidence.read_text(encoding='utf-8'))
            if not item.get('source_url','').startswith('https://www.newcastleunited.com/'):
                raise ValueError('Unrecognized official schedule evidence origin')
            item.update(evidence_path=str(evidence.relative_to(root)),
                        evidence_hash=hashlib.sha256(evidence.read_bytes()).hexdigest())
            observations=pd.concat([observations,pd.DataFrame([item])],ignore_index=True)
        has_calendar=not observations.empty
        observations=pd.concat([observations,payload_observations(root,manifest)],ignore_index=True)
        history_path=reference/'fixture_schedule_history_2627.csv'
        history=pd.read_csv(history_path) if history_path.exists() else pd.DataFrame()
        accepted,history=reconcile(fixtures,observations,periods,now=now,history=history)
        # No fresh observation is not a revocation of accepted historical facts.
        # Keep their original check time; eligibility still requires fresh evidence
        # or a checksum/identity/kickoff/completion-validated local payload.
        stale=accepted.schedule_state.eq('STALE')
        retained=[c for c in fixtures if c in accepted and c not in {'original_kickoff_time'}]
        accepted.loc[stale,retained]=fixtures.loc[stale,retained]
        provider=observations[observations.get('kind',pd.Series(index=observations.index,dtype=object)).eq('schedule') & observations.get('source',pd.Series(index=observations.index,dtype=object)).eq('whoscored')].rename(columns={'provider_match_id':'whoscored_match_id'})
        revised_manifest=build_live_manifest(accepted,existing=manifest,provider_schedule=provider)
        remapped=set(revised_manifest.loc[revised_manifest.resolution_status.eq('PROVIDER_REMAP_REQUIRED'),'canonical_match_id'])
        accepted.loc[accepted.match_id.isin(remapped),'schedule_state']='PROVIDER_REMAP_REQUIRED'
        safe,readiness=acquisition_readiness(root,accepted,now=now)
        blocked=readiness['blocked_fixtures']
        status='CURRENT' if not blocked else 'PARTIAL' if len(safe) else 'BLOCKED'
        errors=source_report.get('errors',{})
        detail='; '.join(f'{source}: {message}' for source,message in errors.items())
        if blocked:detail+=( '; ' if detail else '')+f'{len(blocked)} eligible fixtures require schedule confirmation'
        promote=bool(apply and has_calendar)
        report={'status':status,'checked_at':now,'mode':'APPLY' if apply else 'PREVIEW','source':source_report,
                'states':accepted.schedule_state.value_counts().to_dict(),'history_events':len(history),
                'foundation_promoted':promote,'error':detail or None,
                'safe_fixtures':len(safe),**readiness}
        if apply:
            # Audit precedes promotion; disputed fixtures retain accepted kickoffs.
            if has_calendar:atomic_csv(history,history_path)
            if promote:
                atomic_json({**report,'status':'UPDATING'},report_path)
                atomic_csv(accepted,model/'team_matches_2627.csv')
                perspectives=build_team_fixtures(accepted)
                previous_path=model/'team_fixtures_2627.csv'
                if previous_path.exists():
                    previous=pd.read_csv(previous_path)
                    extras=[c for c in previous if c not in perspectives and c not in {'match_id','club_id'}]
                    perspectives=perspectives.merge(previous[['match_id','club_id',*extras]],on=['match_id','club_id'],how='left',validate='one_to_one')
                atomic_csv(perspectives,previous_path)
                atomic_csv(revised_manifest,reference/'whoscored_season_manifest_2627.csv')
                period_metadata_path=root/'data/raw/fantrax/2627/league/league_metadata_2627_latest.json.metadata.json'
                period_metadata=json.loads(period_metadata_path.read_text()) if period_metadata_path.exists() else {}
                atomic_csv(periods.assign(fantrax_gw=periods.period,start_datetime=periods.period_start,
                           end_datetime=periods.period_end,season='2627',source='Fantrax getLeagueInfo',
                           retrieved_at=period_metadata.get('retrieved_at')),reference/'fantrax_scoring_periods_2627.csv')
            atomic_json(report,report_path)
        return report
    except Exception as exc:
        report={'status':'BLOCKED','checked_at':now,'error_type':type(exc).__name__,'error':str(exc)}
        if apply:atomic_json(report,report_path)
        return report


def main():
    p=argparse.ArgumentParser();p.add_argument('--season',choices=['2627'],default='2627')
    group=p.add_mutually_exclusive_group();group.add_argument('--fresh',action='store_true');group.add_argument('--cache-only',action='store_true')
    p.add_argument('--apply',action='store_true');a=p.parse_args()
    report=synchronize(ROOT,fresh=a.fresh,apply=a.apply);print(json.dumps(report,indent=2));return 0 if report['status'] in {'CURRENT','PARTIAL'} else 2


if __name__=='__main__':raise SystemExit(main())
