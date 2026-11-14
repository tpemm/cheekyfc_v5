"""Read-only cache inspection and deterministic manifest recovery; no networking."""
from __future__ import annotations
import pandas as pd
from integrations.whoscored.controller import validate_completed_cache


def reconcile_cache_manifest(manifest, base, *, fixtures=None, now=None):
    now=pd.Timestamp(now or pd.Timestamp.now(tz='UTC'))
    if now.tzinfo is None:now=now.tz_localize('UTC')
    out=manifest.copy()
    for col in ('acquisition_status','cache_status','planner_status','quality_status','payload_hash',
                'first_acquired_at','last_checked_at','cache_validated_at','cache_validation_error'):
        if col not in out:out[col]=None
        out[col]=out[col].astype(object)
    for index,row in out.iterrows():
        if pd.isna(row.get('whoscored_match_id')):continue
        expected=row.to_dict()
        if fixtures is not None:
            hit=fixtures[fixtures.match_id.eq(row.canonical_match_id)]
            if len(hit)!=1:
                checked={'cache_valid':False,'error_message':'Canonical identity missing or ambiguous'}
            else:
                fixture=hit.iloc[0]
                mismatch=(pd.isna(fixture.get('whoscored_match_id')) or int(fixture.whoscored_match_id)!=int(row.whoscored_match_id)
                          or fixture.home_club_id!=row.home_club_id or fixture.away_club_id!=row.away_club_id)
                if mismatch:
                    checked={'cache_valid':False,'error_message':'PROVIDER_REMAP_REQUIRED: manifest identity conflict'}
                else:
                    expected.update(kickoff=fixture.kickoff_time,date=fixture.date,schedule_state=fixture.schedule_state)
                    checked=validate_completed_cache(base,expected)
        else:
            checked=validate_completed_cache(base,expected)
        if not checked['cache_valid']:
            # Do not turn future fixtures with no cache into acquisition targets.
            if row.get('planner_status') not in {'FUTURE','IN_PROGRESS_OR_TOO_RECENT'}:
                target=base/f"match_{int(row['whoscored_match_id'])}"
                absent=not (target/'raw_match.json').exists() and not (target/'metadata.json').exists() and row.get('acquisition_status') not in {'FAILED','TIMEOUT'}
                out.at[index,'cache_status']='MISSING'
                out.at[index,'quality_status']='MISSING' if absent else 'INVALID'
                out.at[index,'planner_status']='ELIGIBLE_MISSING' if absent else 'FAILED_RETRYABLE'
                out.at[index,'cache_validation_error']=checked.get('error_message')
            continue
        kickoff=pd.to_datetime(expected.get('kickoff',expected.get('date')),utc=True,errors='coerce')
        historical=pd.notna(kickoff) and now-kickoff>pd.Timedelta(hours=48)
        out.at[index,'acquisition_status']='ACQUIRED'
        stable=str(row.get('cache_status'))=='STABLE' and str(row.get('payload_hash'))==str(checked['payload_hash'])
        out.at[index,'cache_status']='HISTORICAL_VALIDATED' if historical else 'STABLE' if stable else 'PRELIMINARY'
        out.at[index,'planner_status']='HISTORICAL_VALIDATED' if historical else 'STABLE' if stable else 'ELIGIBLE_PRELIMINARY'
        out.at[index,'quality_status']='VALID'
        out.at[index,'payload_hash']=checked['payload_hash']
        out.at[index,'event_count']=checked['event_count']
        out.at[index,'lineup_count']=checked['lineup_count']
        if pd.isna(row.get('first_acquired_at')):out.at[index,'first_acquired_at']=checked.get('retrieved_at')
        out.at[index,'last_checked_at']=checked.get('retrieved_at')
        out.at[index,'cache_validated_at']=now.isoformat()
        out.at[index,'cache_validation_error']=None
        for field in ('kickoff','date','schedule_state'):
            if field in expected:out.at[index,field]=expected[field]
    return out
