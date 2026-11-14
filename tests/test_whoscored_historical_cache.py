import hashlib
import json
from pathlib import Path
import pandas as pd
import pytest
from analytics.teams.schedule_sync import read_sync_guard
from integrations.whoscored.cache_reconciliation import reconcile_cache_manifest
from integrations.whoscored.live_refresh import acquisition_plan, validated_cache_manifest

NOW='2026-10-11T20:00:00Z'


def setup(root):
    f=pd.DataFrame([dict(match_id='m1',canonical_match_id='m1',whoscored_match_id=7,home_club_id='nottingham_forest',away_club_id='coventry_city',kickoff_time='2026-09-19T16:30:00Z',date='2026-09-19',schedule_state='CURRENT',schedule_checked_at='2026-09-21T23:00:00Z')])
    model=root/'data/models/season_2627';model.mkdir(parents=True)
    f.to_csv(model/'team_matches_2627.csv',index=False)
    q=root/'data/quality/season_2627';q.mkdir(parents=True)
    (q/'schedule_sync_latest.json').write_text(json.dumps({'status':'CURRENT'}))
    base=root/'data/raw/whoscored/2627/poc';target=base/'match_7';target.mkdir(parents=True)
    players=[{'isFirstEleven':True} for _ in range(11)]
    payload=dict(home=dict(name='Nottingham Forest',players=players),away=dict(name='Coventry',players=players),events=[{'id':1}],elapsed='FT',startDate='2026-09-19T00:00:00',startTime='2026-09-19T17:30:00')
    raw=json.dumps(payload).encode();(target/'raw_match.json').write_bytes(raw)
    (target/'metadata.json').write_text(json.dumps(dict(status='acquired',canonical_match_id='m1',whoscored_match_id=7,retrieved_at='2026-09-22T00:22:41Z',checksum=hashlib.sha256(raw).hexdigest())))
    m=f.rename(columns={'kickoff_time':'kickoff'}).assign(acquisition_status='FAILED',cache_status='MISSING',planner_status='FAILED_RETRYABLE',resolution_status='RESOLVED_EXACT')
    return f,m,base


def test_historical_exemption_is_scoped_and_global_guard_stays_strict(tmp_path):
    f,m,b=setup(tmp_path)
    more=pd.concat([f,f.assign(match_id='m2',canonical_match_id='m2',whoscored_match_id=8,schedule_state='SCHEDULE_DISAGREEMENT')])
    more.to_csv(tmp_path/'data/models/season_2627/team_matches_2627.csv',index=False)
    assert len(read_sync_guard(tmp_path,canonical_match_id='m1',whoscored_match_id=7,now=NOW))==1
    with pytest.raises(ValueError,match='2 eligible'):read_sync_guard(tmp_path,now=NOW)


@pytest.mark.parametrize('fault',['checksum','canonical','partial','time','clubs','remap','disagreement','missing'])
def test_invalid_cache_cannot_repair_or_exempt(tmp_path,fault):
    f,m,b=setup(tmp_path);p=b/'match_7/raw_match.json';meta=b/'match_7/metadata.json'
    d=json.loads(p.read_text());metadata=json.loads(meta.read_text())
    if fault=='checksum':metadata['checksum']='bad'
    if fault=='canonical':metadata['canonical_match_id']='wrong'
    if fault=='partial':d['elapsed']='HT'
    if fault=='time':d['startTime']='2026-09-19T18:30:00'
    if fault=='clubs':d['home']['name']='Arsenal'
    if fault=='remap':f['whoscored_match_id']=8
    if fault=='disagreement':f['schedule_state']='SCHEDULE_DISAGREEMENT'
    p.write_text(json.dumps(d))
    if fault!='checksum':metadata['checksum']=hashlib.sha256(p.read_bytes()).hexdigest()
    meta.write_text(json.dumps(metadata))
    if fault=='missing':p.unlink()
    f.to_csv(tmp_path/'data/models/season_2627/team_matches_2627.csv',index=False)
    with pytest.raises(ValueError):read_sync_guard(tmp_path,canonical_match_id='m1',whoscored_match_id=7,now=NOW)
    out=reconcile_cache_manifest(m,b,fixtures=f,now=NOW)
    assert out.iloc[0].cache_status=='MISSING' and out.iloc[0].planner_status=='FAILED_RETRYABLE'


def test_manifest_recovery_is_idempotent_and_planner_skips_network(tmp_path):
    f,m,b=setup(tmp_path)
    out=reconcile_cache_manifest(m,b,fixtures=f,now=NOW)
    assert out.iloc[0].acquisition_status=='ACQUIRED'
    assert out.iloc[0].cache_status=='HISTORICAL_VALIDATED'
    assert out.iloc[0].event_count==1 and out.iloc[0].lineup_count==22
    pd.testing.assert_frame_equal(out,reconcile_cache_manifest(out,b,fixtures=f,now=NOW))
    plan=acquisition_plan(out);assert plan['would_acquire']==plan['would_recheck']==0
    recovered,_=validated_cache_manifest(m,b)
    assert recovered.iloc[0].acquisition_status=='ACQUIRED'
    assert acquisition_plan(recovered)['would_acquire']==0


def test_old_kickoff_and_model_completed_flag_are_not_proof(tmp_path):
    f,m,b=setup(tmp_path);(b/'match_7/raw_match.json').unlink()
    f['completed']=True;f.to_csv(tmp_path/'data/models/season_2627/team_matches_2627.csv',index=False)
    with pytest.raises(ValueError):read_sync_guard(tmp_path,canonical_match_id='m1',whoscored_match_id=7,now=NOW)


def test_fresh_requested_fixture_does_not_depend_on_other_rows(tmp_path):
    f,m,b=setup(tmp_path);(b/'match_7/raw_match.json').unlink()
    other=f.assign(match_id='m2',canonical_match_id='m2',whoscored_match_id=8)
    f['schedule_checked_at']=NOW
    pd.concat([f,other]).to_csv(tmp_path/'data/models/season_2627/team_matches_2627.csv',index=False)
    assert len(read_sync_guard(tmp_path,canonical_match_id='m1',whoscored_match_id=7,now=NOW))==1
    with pytest.raises(ValueError,match='1 eligible'):read_sync_guard(tmp_path,now=NOW)


def test_manifest_remap_flag_cannot_be_recovered(tmp_path):
    f,m,b=setup(tmp_path);m['resolution_status']='PROVIDER_REMAP_REQUIRED'
    out=reconcile_cache_manifest(m,b,fixtures=f,now=NOW)
    assert out.iloc[0].cache_status=='MISSING'


def test_unrelated_batch_block_does_not_override_verified_target(tmp_path):
    setup(tmp_path);report=tmp_path/'data/quality/season_2627/schedule_sync_latest.json'
    report.write_text(json.dumps({'status':'BLOCKED','reason':'another fixture'}))
    assert len(read_sync_guard(tmp_path,canonical_match_id='m1',whoscored_match_id=7,now=NOW))==1
    with pytest.raises(ValueError):read_sync_guard(tmp_path,now=NOW)
    report.write_text(json.dumps({'status':'UPDATING'}))
    with pytest.raises(ValueError):read_sync_guard(tmp_path,canonical_match_id='m1',whoscored_match_id=7,now=NOW)
