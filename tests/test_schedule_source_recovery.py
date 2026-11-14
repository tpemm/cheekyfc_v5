"""Offline fallback/catch-up regressions. Every mutation targets tmp_path."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

import pandas as pd
import pytest

from analytics.teams.schedule_sync import read_sync_guard, validate_payload_schedule
from integrations.schedule_sources import acquire_schedules
from integrations.whoscored.cache_reconciliation import reconcile_cache_manifest
from scripts.sync_fixture_schedule import synchronize

NOW='2026-11-10T23:00:00Z'
OLD='2026-09-20T13:00:00+00:00'
NEW='2026-10-01T13:00:00+00:00'


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(subprocess,'run',lambda *a,**kw:pytest.fail('Real subprocess forbidden'))
    monkeypatch.setattr('core.services.machine_role.require_commissioner_writer',lambda *a:None)


def source_inputs(root):
    project=Path(__file__).resolve().parents[1]
    ref=root/'data/reference';ref.mkdir(parents=True)
    (ref/'premier_league_clubs_2627.csv').write_bytes((project/'data/reference/premier_league_clubs_2627.csv').read_bytes())
    sofa=pd.read_csv(project/'data/raw/soccerdata/coverage_2627/sofascore/sofascore__read_schedule.csv')
    ws=pd.read_csv(project/'data/reference/whoscored_season_manifest_2627.csv')[['whoscored_match_id','kickoff','home_club_id','away_club_id']]
    return sofa,ws


@pytest.mark.parametrize('failed',[{'sofascore'},{'whoscored'},{'sofascore','whoscored'},set()])
def test_sources_attempted_independently_and_good_snapshot_preserved(tmp_path,failed):
    sofa,ws=source_inputs(tmp_path);calls=[]
    base=tmp_path/'data/raw/schedules/2627';base.mkdir(parents=True)
    latest=base/'latest.json';latest.write_text('{"previous":"accepted"}');before=latest.read_bytes()
    def fetch(name,frame):
        def run(path):
            calls.append(name)
            if name in failed:raise ConnectionError('HTTP 403 Forbidden')
            return frame
        return run
    obs,report=acquire_schedules(tmp_path,fresh=True,now=NOW,sofa_fetch=fetch('sofascore',sofa),ws_fetch=fetch('whoscored',ws))
    assert calls==['sofascore','whoscored']
    assert set(report['errors'])==failed and len(obs)==380*(2-len(failed))
    assert all('403' in e for e in report['errors'].values())
    if len(failed)==2:assert latest.read_bytes()==before and report['status']=='UNAVAILABLE'
    else:
        restored,_=acquire_schedules(tmp_path,fresh=False,now=NOW)
        assert len(restored)==len(obs)


def foundation(root):
    model=root/'data/models/season_2627';model.mkdir(parents=True)
    ref=root/'data/reference';ref.mkdir(parents=True)
    rows=[]
    for mid,kickoff,home,away,period in [(1,OLD,'arsenal','chelsea',5),(2,NEW,'liverpool','everton',6)]:
        rows.append(dict(match_id=f'soccerdata:sofascore:{mid}',canonical_match_id=f'soccerdata:sofascore:{mid}',provider_match_id=mid,whoscored_match_id=mid*10,
                         kickoff_time=kickoff,date=kickoff[:10],home_club_id=home,away_club_id=away,home_club=home,away_club=away,
                         status='scheduled',completed=False,round=period,fantrax_period=period,competition='Premier League',competition_type='league',
                         schedule_state='CURRENT',schedule_checked_at='2026-09-21T23:00:00Z'))
    f=pd.DataFrame(rows);f.to_csv(model/'team_matches_2627.csv',index=False)
    m=f.rename(columns={'kickoff_time':'kickoff'}).assign(acquisition_status='',cache_status='MISSING',quality_status='MISSING',planner_status='ELIGIBLE_MISSING',resolution_status='RESOLVED_EXACT')
    m.to_csv(ref/'whoscored_season_manifest_2627.csv',index=False)
    league=root/'data/raw/fantrax/2627/league';league.mkdir(parents=True)
    (league/'league_metadata_2627_latest.json').write_text(json.dumps({'scoringPeriods':[
        dict(number=5,startDate='2026-09-01T00:00:00Z',endDate='2026-09-30T23:59:59Z'),
        dict(number=6,startDate='2026-10-01T00:00:00Z',endDate='2027-05-30T23:59:59Z')]}))
    cache=root/'data/raw/whoscored/2627/poc/match_10';cache.mkdir(parents=True)
    starters=[{'isFirstEleven':True} for _ in range(11)]
    payload=dict(home=dict(name='Arsenal',players=starters),away=dict(name='Chelsea',players=starters),events=[{'id':1}],elapsed='FT',startDate=OLD[:10],startTime='2026-09-20T14:00:00')
    raw=json.dumps(payload).encode();(cache/'raw_match.json').write_bytes(raw)
    (cache/'metadata.json').write_text(json.dumps(dict(status='acquired',canonical_match_id=rows[0]['match_id'],whoscored_match_id=10,checksum=hashlib.sha256(raw).hexdigest(),retrieved_at='2026-09-22T00:00:00Z')))
    return f,m


def calendar(f,source='whoscored'):
    return pd.DataFrame([dict(canonical_match_id=r.match_id,provider_match_id=r.whoscored_match_id if source=='whoscored' else r.provider_match_id,
                             source=source,kind='schedule',observed_at=NOW,validated=True,kickoff=r.kickoff_time,
                             home_club_id=r.home_club_id,away_club_id=r.away_club_id,status='scheduled') for r in f.itertuples()])


def test_403_fallback_confirms_only_unchanged_identity(tmp_path):
    f,_=foundation(tmp_path)
    def fetch(*a,**kw):return calendar(f),{'status':'PARTIAL','errors':{'sofascore':'HTTP 403 Forbidden'}}
    report=synchronize(tmp_path,fresh=True,apply=True,now=NOW,acquisition=fetch)
    assert report['status']=='CURRENT' and '403' in report['error']
    after=pd.read_csv(tmp_path/'data/models/season_2627/team_matches_2627.csv')
    assert after.match_id.tolist()==f.match_id.tolist() and after.whoscored_match_id.tolist()==[10,20]
    assert after.kickoff_time.tolist()==f.kickoff_time.tolist()
    assert len(read_sync_guard(tmp_path,allow_partial=True,now=NOW))==2


def test_both_unavailable_retain_historical_proof_without_refreshing_dates(tmp_path):
    f,_=foundation(tmp_path);path=tmp_path/'data/models/season_2627/team_matches_2627.csv';before=path.read_bytes()
    def fetch(*a,**kw):return pd.DataFrame(),{'status':'UNAVAILABLE','errors':{'sofascore':'403','whoscored':'timeout'}}
    for _ in range(2):
        report=synchronize(tmp_path,fresh=True,apply=True,now=NOW,acquisition=fetch)
        assert report['status']=='PARTIAL' and not report['foundation_promoted']
        assert len(report['blocked_fixtures'])==1 and path.read_bytes()==before
        safe=read_sync_guard(tmp_path,allow_partial=True,now=NOW)
        assert safe.match_id.tolist()==[f.iloc[0].match_id]
        assert safe.iloc[0].schedule_checked_at==f.iloc[0].schedule_checked_at
        with pytest.raises(ValueError):read_sync_guard(tmp_path,canonical_match_id=f.iloc[1].match_id,whoscored_match_id=20,now=NOW)


@pytest.mark.parametrize('fault',['reschedule','remap','club'])
def test_single_source_changes_remain_blocked(tmp_path,fault):
    f,_=foundation(tmp_path);obs=calendar(f)
    if fault=='reschedule':obs.loc[1,'kickoff']='2026-10-02T13:00:00Z'
    if fault=='remap':obs.loc[1,'provider_match_id']=999
    if fault=='club':obs.loc[1,'home_club_id']='arsenal'
    report=synchronize(tmp_path,fresh=True,apply=True,now=NOW,acquisition=lambda *a,**kw:(obs,{'status':'PARTIAL'}))
    assert report['status']=='PARTIAL' and len(report['blocked_fixtures'])==1
    after=pd.read_csv(tmp_path/'data/models/season_2627/team_matches_2627.csv')
    assert after.iloc[1].kickoff_time==NEW and after.iloc[1].whoscored_match_id==20
    with pytest.raises(ValueError):read_sync_guard(tmp_path,canonical_match_id=f.iloc[1].match_id,whoscored_match_id=20,now=NOW)


def test_future_disagreement_does_not_block_confirmed_past(tmp_path):
    f,_=foundation(tmp_path);f.loc[1,'kickoff_time']='2026-12-01T13:00:00Z'
    f.to_csv(tmp_path/'data/models/season_2627/team_matches_2627.csv',index=False)
    ws=calendar(f);ws.loc[1,'kickoff']='2026-12-02T13:00:00Z'
    obs=pd.concat([calendar(f,'sofascore'),ws])
    report=synchronize(tmp_path,fresh=True,apply=True,now=NOW,acquisition=lambda *a,**kw:(obs,{'status':'ACQUIRED'}))
    assert report['status']=='CURRENT' and report['states']['SCHEDULE_DISAGREEMENT']==1
    assert report['blocked_fixtures']==[]


def test_strict_payload_check_unchanged_by_fallback(tmp_path):
    f,_=foundation(tmp_path)
    with pytest.raises(ValueError,match='date mismatch'):
        validate_payload_schedule({'startDate':'2026-09-21'},f.iloc[0].to_dict())


def test_recovery_after_outage_confirms_missing_fixture(tmp_path):
    f,_=foundation(tmp_path)
    failed=lambda *a,**kw:(pd.DataFrame(),{'errors':{'sofascore':'403','whoscored':'timeout'}})
    assert synchronize(tmp_path,fresh=True,apply=True,now=NOW,acquisition=failed)['status']=='PARTIAL'
    recovered=lambda *a,**kw:(calendar(f),{'status':'PARTIAL','errors':{'sofascore':'403'}})
    assert synchronize(tmp_path,fresh=True,apply=True,now=NOW,acquisition=recovered)['status']=='CURRENT'
    assert len(read_sync_guard(tmp_path,allow_partial=True,now=NOW))==2


def test_gw5_to_gw10_catchup_preserves_finalized_period(monkeypatch,tmp_path):
    from core.services import refresh_execution as execution
    periods=[]
    for p in range(1,12):
        start=pd.Timestamp('2026-09-01T00:00:00Z')+pd.Timedelta(days=7*(p-1))
        periods.append(dict(number=p,startDate=start.isoformat(),endDate=(start+pd.Timedelta(days=7)-pd.Timedelta(seconds=1)).isoformat()))
    monkeypatch.setattr(execution,'valid_cached_period',lambda root,p:p<=5)
    monkeypatch.setattr(execution,'read_period_metadata',lambda root,p:{'finalized':p==1,'retrieved_at':'2026-09-30T00:00:00Z'})
    plan=execution.relevant_periods({'scoringPeriods':periods},tmp_path,now='2026-11-05T12:00:00Z')
    assert plan['current']==10 and plan['targets']==list(range(2,11))


def test_understat_catchup_rechecks_are_explicit_and_stop_when_stable(monkeypatch,tmp_path):
    from scripts import refresh_understat_live as understat
    monkeypatch.setattr(understat,'ROOT',tmp_path)
    raw=tmp_path/'data/raw/understat/2627';raw.mkdir(parents=True)
    model=tmp_path/'data/models/season_2627';model.mkdir(parents=True)
    ref=tmp_path/'data/reference';ref.mkdir(parents=True)
    manifest=pd.DataFrame([dict(canonical_match_id=f'm{i}',home_club_id=f'home{i}',away_club_id=f'away{i}',planner_status='HISTORICAL_VALIDATED' if i<50 else 'ELIGIBLE_MISSING') for i in range(100)])
    manifest.to_csv(ref/'whoscored_season_manifest_2627.csv',index=False)
    pd.DataFrame([dict(match_id=f'm{i}',fantrax_period=i//10+1) for i in range(100)]).to_csv(model/'team_matches_2627.csv',index=False)
    monkeypatch.setattr(understat,'build_live_manifest',lambda *a,**kw:manifest)
    cached=pd.DataFrame([dict(game_id=i,home_team=f'home{i}',away_team=f'away{i}',has_data=True,home_xg=1,away_xg=2,maturity='PRELIMINARY',retrieved_at='2026-09-01T00:00:00Z') for i in range(40)])
    path=raw/'understat_schedule_2627_ENG-Premier_League.csv';cached.to_csv(path,index=False)
    pd.DataFrame([dict(game_id=i,player_id=i) for i in range(40)]).to_csv(raw/'understat_player_match_stats_2627_ENG-Premier_League.csv',index=False)
    plan=understat.refresh_plan()
    assert plan['missing_matches']==60 and plan['recheck_match_ids']==list(range(40))
    cached['maturity']='STABLE';cached.to_csv(path,index=False)
    assert understat.refresh_plan()['recheck_match_ids']==[]


def test_missing_is_not_reported_as_failed_acquisition(tmp_path):
    _,m=foundation(tmp_path)
    out=reconcile_cache_manifest(m,tmp_path/'data/raw/whoscored/2627/poc',now=NOW)
    assert out.iloc[0].planner_status=='HISTORICAL_VALIDATED'
    assert out.iloc[1].planner_status=='ELIGIBLE_MISSING'


def test_audit_boundary_blocks_production_write_and_subprocess():
    if os.environ.get('FANTRAX_OFFLINE_TESTS')!='1':pytest.skip('Opt-in offline audit boundary')
    root=Path(__file__).resolve().parents[1]
    with pytest.raises(RuntimeError,match='production write'):
        (root/'data/offline_test_must_never_exist.json').open('w')
    with pytest.raises(RuntimeError,match='subprocess.Popen'):
        subprocess.Popen(['must-not-launch'])
