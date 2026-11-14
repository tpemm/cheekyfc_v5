"""Offline controller scenarios: no provider calls, production writes or Git."""
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from core.services import refresh_execution as execution
from scripts import weekly_commissioner_refresh as commissioner


@pytest.fixture(autouse=True)
def forbid_real_subprocesses(monkeypatch):
    def forbidden(*args,**kwargs):
        pytest.fail('Offline controller tests must not execute subprocesses')
    monkeypatch.setattr(subprocess,'run',forbidden)


@pytest.mark.parametrize('age,state', [(-24,'scheduled'), (1,'live_or_recent'), (5,'awaiting_provider')])
def test_match_state_does_not_invent_completion(age,state):
    now=pd.Timestamp('2026-10-11T12:00:00Z')
    frame=pd.DataFrame([{'kickoff':now-pd.Timedelta(hours=age),'completed':True}])
    counts=execution.match_states(frame,now=now)
    assert counts[state]==1 and counts['completed_validated']==0


def test_postponed_and_validated_history():
    frame=pd.DataFrame([{'kickoff':None,'schedule_state':'POSTPONED_TBD'},
                        {'kickoff':'2026-08-01','cache_status':'HISTORICAL_VALIDATED','quality_status':'VALID','cache_validated_at':'2026-10-11T12:00Z'}])
    counts=execution.match_states(frame,now='2026-10-11T12:00Z')
    assert counts['postponed_or_unknown']==counts['completed_validated']==1


def test_overlapping_periods_corrections_and_finalized_protection(monkeypatch,tmp_path):
    league={'scoringPeriods':[{'number':p,'startDate':start,'endDate':end} for p,start,end in
                             [(1,'2026-08-01','2026-08-07'),(2,'2026-10-01','2026-10-20'),
                              (3,'2026-10-10','2026-10-17'),(4,'2026-10-18','2026-10-25')]]}
    monkeypatch.setattr(execution,'valid_cached_period',lambda root,p:True)
    monkeypatch.setattr(execution,'read_period_metadata',lambda root,p:{'finalized':p==1,'retrieved_at':'2026-10-01T00:00:00Z'})
    plan=execution.relevant_periods(league,tmp_path,now='2026-10-11T12:00Z')
    assert plan['targets']==[2,3] and plan['periods']==[1,2,3]


def test_recent_cache_not_reacquired(monkeypatch,tmp_path):
    league={'scoringPeriods':[{'number':1,'startDate':'2026-10-01','endDate':'2026-10-20'}]}
    monkeypatch.setattr(execution,'valid_cached_period',lambda *a:True)
    monkeypatch.setattr(execution,'read_period_metadata',lambda *a:{'retrieved_at':'2026-10-11T11:45:00Z'})
    assert not execution.relevant_periods(league,tmp_path,now='2026-10-11T12:00Z')['targets']


def test_stage_retry_bounded_and_journaled(tmp_path):
    calls=[];sleeps=[];report={'stages':[]}
    def run(*args,**kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess([],1)
    runner=execution.StageRunner(tmp_path,tmp_path/'report.json',report,execute=run,sleep=sleeps.append)
    assert not runner.run('outage',['offline'],retry=True)
    assert len(calls)==2 and sleeps==[2]
    assert json.loads((tmp_path/'report.json').read_text())['stages'][0]['status']=='FAIL'


def test_interrupted_models_restore_without_touching_development(tmp_path):
    model=tmp_path/'data/models/season_2627';model.mkdir(parents=True)
    original=model/'product.csv';original.write_text('accepted')
    dev=tmp_path/'development.py';dev.write_text('unrelated work')
    checkpoint=execution.ProductCheckpoint(tmp_path,'2627');checkpoint.begin()
    original.write_text('partial');(model/'new.csv').write_text('partial')
    assert execution.ProductCheckpoint(tmp_path,'2627').restore()
    assert original.read_text()=='accepted' and not (model/'new.csv').exists()
    assert dev.read_text()=='unrelated work'


def scenario(monkeypatch,tmp_path,*,pending=0,live=0,failure=None,quality_errors=(),publish_status='PUBLISHED',available=50,schedule_status='CURRENT'):
    model=tmp_path/'data/models/season_2627';model.mkdir(parents=True)
    (model/'product.csv').write_text('accepted')
    config=SimpleNamespace(model_root=model,manager_count=12,season_id='2627')
    monkeypatch.setattr(commissioner,'ROOT',tmp_path)
    monkeypatch.setattr(commissioner,'load_live_season_config',lambda:config)
    monkeypatch.setattr(commissioner,'require_commissioner_writer',lambda *a:None)
    monkeypatch.setattr(commissioner,'build_fingerprint',lambda season:'same-input')
    monkeypatch.setattr(commissioner,'read_sync_guard',lambda *a,**kw:pd.DataFrame())
    quality=tmp_path/'data/quality/season_2627';quality.mkdir(parents=True)
    pd.DataFrame([{'error_count':0}]).to_csv(quality/'live_season_quality_summary.csv',index=False)
    monkeypatch.setattr(execution,'quality_checks',lambda *a:list(quality_errors))
    calls=[];publications=[]
    state={'period_selection':{'current':5,'periods':[1,2,3,4,5],'targets':[5],'completed':[1,2,3,4]},
           'match_states':{'live_or_recent':live},'schedule_sync':schedule_status,
           'manager_csv_current':12,'manager_csv_expected':12,'all_player_state':'CURRENT',
           'whoscored':{'stable':available,'preliminary':0,'would_acquire':pending,'missing_eligible':pending,'failed_retryable':0},
           'understat':{'missing_matches':pending,'cached_completed_matches':available,'maturity':{'preliminary':0}}}
    class Runner:
        def __init__(self,root,path,report):self.report=report
        def run(self,name,cmd,**kwargs):
            calls.append(name)
            if name=='schedule_sync' and schedule_status=='PARTIAL':
                path=tmp_path/'data/quality/season_2627/schedule_sync_latest.json'
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(json.dumps({'status':'PARTIAL','error':'sofascore: HTTP 403; one eligible fixture requires confirmation'}))
            if name=='core_build':(model/'product.csv').write_text('new')
            self.report['stages'].append({'stage':name,'status':'FAIL' if name==failure else 'PASS'})
            return name!=failure
    from core.services.refresh_publisher import PublishResult
    def publisher(*args,**kwargs):
        publications.append(kwargs)
        return PublishResult(publish_status,blockers=('Unrelated development changes',) if publish_status=='BLOCKED' else ())
    def run(**kwargs):
        code=commissioner.run_smart_commissioner('2627',runner_factory=Runner,planner=lambda season:state,publisher=publisher,**kwargs)
        return code,json.loads((tmp_path/'data/quality/season_2627/smart_refresh_latest.json').read_text())
    return run,calls,publications,model


def test_dependency_order_and_repeated_cache_only_run(monkeypatch,tmp_path):
    run,calls,pubs,model=scenario(monkeypatch,tmp_path)
    code,report=run(cache_only=True)
    assert code==0 and not pubs and not any('acquisition' in c or c=='schedule_sync' for c in calls)
    assert calls.index('understat_products')<calls.index('whoscored_products')<calls.index('participation')<calls.index('unified_models')<calls.index('propagation_audit')
    calls.clear();_,second=run(cache_only=True)
    assert calls==['cache_reconciliation','final_refresh_status'] and second['models_skipped']


@pytest.mark.parametrize('failure',['whoscored_products'])
def test_failures_block_publication_and_dependants(monkeypatch,tmp_path,failure):
    run,calls,pubs,model=scenario(monkeypatch,tmp_path,failure=failure)
    code,report=run()
    assert code==2 and report['quality']=='FAIL' and not pubs
    assert 'propagation_audit' not in calls and (model/'product.csv').read_text()=='new'
    if failure=='schedule_sync':
        assert 'understat_acquisition' not in calls
        assert 'fantrax_weekly_gw5' in calls


def test_partial_schedule_rebuilds_independently_valid_products(monkeypatch,tmp_path):
    run,calls,pubs,model=scenario(monkeypatch,tmp_path,schedule_status='PARTIAL')
    code,report=run()
    assert code==0 and not pubs and 'core_build' in report['models_rebuilt']
    assert 'understat_acquisition' in calls and 'whoscored_acquisition' in calls
    assert 'fantrax_weekly_gw5' in calls and 'core_build' in calls
    assert any('403' in problem for problem in report['problems'])
    assert (model/'product.csv').read_text()=='new'


@pytest.mark.parametrize('pending,live',[(1,0),(0,1)])
def test_provider_delay_and_midgame_are_warn_not_complete(monkeypatch,tmp_path,pending,live):
    run,calls,pubs,_=scenario(monkeypatch,tmp_path,pending=pending,live=live)
    code,report=run()
    assert code==0 and report['quality']=='PARTIAL' and not pubs


def test_real_quality_failure_rolls_back(monkeypatch,tmp_path):
    run,_,pubs,model=scenario(monkeypatch,tmp_path,quality_errors=['Duplicate exact identities'])
    code,report=run(cache_only=True)
    assert code==2 and report['previous_models_restored'] and not pubs
    assert (model/'product.csv').read_text()=='new'


def test_publish_block_preserves_local_success(monkeypatch,tmp_path):
    run,_,pubs,model=scenario(monkeypatch,tmp_path,publish_status='BLOCKED')
    _,report=run()
    assert report['quality']=='PASS' and report['publication']['status']=='BLOCKED'
    assert pubs and (model/'product.csv').read_text()=='new'


def test_plan_never_executes_pipeline(monkeypatch,capsys):
    monkeypatch.setattr(commissioner,'load_live_season_config',lambda:SimpleNamespace(season_id='2627'))
    monkeypatch.setattr(commissioner,'smart_plan',lambda season:{'season':season})
    monkeypatch.setattr(commissioner,'run_smart_commissioner',lambda *a,**kw:pytest.fail('plan attempted mutation'))
    assert commissioner.smart_main(['--plan','--cache-only'])==0
    assert 'PLAN_ONLY' in capsys.readouterr().out


def test_finalization_gate_scopes_season_reconciliation_to_requested_period():
    period_rows=pd.DataFrame({'period':[10,10],'period_complete':[True,True]})
    rows=[]
    for period in range(1,11):
        rows.extend({'period':period,'fantrax_team_id':f'team-{team}','diff_matchup_vs_live':0.0,
                     'diff_matchup_vs_csv':0.0,'status':'EXACT_ALL'} for team in range(12))
    eligible,problems=commissioner.finalization_gate(
        10,period_rows,{'validation_status':'valid','matchup_rows':6,'team_coverage':12},pd.DataFrame(rows))
    assert eligible and not problems


def test_finalization_uses_agreeing_official_live_authority_not_stale_csv():
    period_rows=pd.DataFrame({'period':[10],'period_complete':[True]})
    reconciliation=pd.DataFrame([
        {'period':10,'fantrax_team_id':f'team-{team}','diff_matchup_vs_live':0.0,
         'diff_matchup_vs_csv':1.5,'status':'SOURCE_STATE_DIFFERENCE'} for team in range(12)])
    eligible,problems=commissioner.finalization_gate(
        10,period_rows,{'validation_status':'valid','matchup_rows':6,'team_coverage':12},reconciliation)
    assert eligible and not problems


def test_finalization_rejects_official_live_disagreement_and_incomplete_period():
    reconciliation=pd.DataFrame([
        {'period':10,'fantrax_team_id':f'team-{team}','diff_matchup_vs_live':1.0 if team==4 else 0.0}
        for team in range(12)])
    eligible,problems=commissioner.finalization_gate(
        10,pd.DataFrame({'period_complete':[False]}),
        {'validation_status':'valid','matchup_rows':6,'team_coverage':12},reconciliation)
    assert not eligible
    assert 'period model rows are not complete' in problems
    assert 'official matchup and live scoring totals do not agree' in problems


def test_understat_provider_unavailable_is_not_a_fantrax_finalization_failure():
    stages=[{'stage':'understat_acquisition','returncode':75,'optional':True},
            {'stage':'commissioner_finalization','returncode':0}]
    assert commissioner.blocking_stage_failures(stages)==[]
    assert commissioner.blocking_stage_failures([*stages,{'stage':'core_build','returncode':1}])[-1]['stage']=='core_build'


def test_finalization_updates_publishable_period_status():
    status=pd.DataFrame([{'period':9,'status':'ACQUIRED','row_count':711,'finalized':False},
                         {'period':10,'status':'ACQUIRED','row_count':711,'finalized':False}])
    metadata={'status':'ACQUIRED','row_count':711,'checksum':'verified','retrieved_at':'2026-11-14T16:05:03+00:00',
              'unresolved_players':0,'validation_status':'valid'}
    result=commissioner.finalized_period_status(status,10,metadata).set_index('period')
    assert bool(result.loc[10,'finalized'])
    assert not bool(result.loc[9,'finalized'])
    assert result.loc[10,'checksum']=='verified'
    manifest=commissioner.finalization_manifest({'status':'ACQUIRED','finalized':True},'2627',10)
    assert manifest['status']=='FINALIZED' and manifest['season']=='2627' and manifest['period']==10


def test_understat_counts_historical_validated_matches(monkeypatch,tmp_path):
    from scripts import refresh_understat_live as understat
    monkeypatch.setattr(understat,'ROOT',tmp_path)
    model=tmp_path/'data/models/season_2627';model.mkdir(parents=True)
    reference=tmp_path/'data/reference';reference.mkdir(parents=True)
    raw=tmp_path/'data/raw/understat/2627';raw.mkdir(parents=True)
    pd.DataFrame([{'match_id':'m1','fantrax_period':5}]).to_csv(model/'team_matches_2627.csv',index=False)
    manifest=pd.DataFrame([{'canonical_match_id':'m1','home_club_id':'arsenal','away_club_id':'chelsea','planner_status':'HISTORICAL_VALIDATED'}])
    manifest.to_csv(reference/'whoscored_season_manifest_2627.csv',index=False)
    monkeypatch.setattr(understat,'build_live_manifest',lambda *a,**kw:manifest)
    pd.DataFrame([{'game_id':11,'has_data':True,'home_team':'Arsenal','away_team':'Chelsea','home_xg':1,'away_xg':2,'maturity':'PRELIMINARY','retrieved_at':'2026-01-01T00:00:00+00:00'}]).to_csv(raw/'understat_schedule_2627_ENG-Premier_League.csv',index=False)
    pd.DataFrame([{'game_id':11,'player_id':1}]).to_csv(raw/'understat_player_match_stats_2627_ENG-Premier_League.csv',index=False)
    plan=understat.refresh_plan()
    assert plan['expected_completed_matches']==plan['cached_completed_matches']==1
    assert plan['recheck_match_ids']==[11]


def test_timeout_and_unrelated_files_are_not_retried_as_builds(tmp_path):
    def timeout(*args,**kwargs):raise subprocess.TimeoutExpired('builder',1)
    report={'stages':[]}
    runner=execution.StageRunner(tmp_path,tmp_path/'report.json',report,execute=timeout)
    assert not runner.run('builder',['offline'])
    assert report['stages'][0]['returncode']==124 and report['stages'][0]['attempts']==1


def test_no_publish_flag_preserves_success(monkeypatch,tmp_path):
    run,_,pubs,model=scenario(monkeypatch,tmp_path)
    code,report=run(no_publish=True)
    assert code==0 and report['quality']=='PASS' and not pubs


def test_understat_outage_does_not_block_validated_builds(monkeypatch,tmp_path):
    run,calls,pubs,_=scenario(monkeypatch,tmp_path,failure='understat_acquisition')
    code,report=run(no_publish=True)
    assert code==0 and report['quality']=='PARTIAL' and not pubs
    assert 'core_build' in calls and 'propagation_audit' in calls


def test_optional_bzzoiro_build_failure_does_not_block_other_analytics(monkeypatch,tmp_path):
    run,calls,pubs,_=scenario(monkeypatch,tmp_path,failure='bzzoiro_products')
    # Present a cache so the optional stage is attempted by the controller.
    raw=tmp_path/'data/raw/bzzoiro/2627';raw.mkdir(parents=True)
    (raw/'events.json').write_text('{"results": []}')
    code,report=run(no_publish=True)
    assert code==0 and report['quality']=='PASS'
    assert 'bzzoiro_products' in calls and 'whoscored_products' in calls and 'propagation_audit' in calls
    assert any('Bzzoiro product build failed' in warning for warning in report['optional_warnings'])


def test_whoscored_only_missing_and_due_preliminary_are_acquired():
    from scripts.weekly_advanced_refresh import acquisition_targets
    frame=pd.DataFrame({'whoscored_match_id':[1,2,3,4],
                        'planner_status':['HISTORICAL_VALIDATED','ELIGIBLE_MISSING','ELIGIBLE_PRELIMINARY','ELIGIBLE_PRELIMINARY'],
                        'last_checked_at':['2026-09-01','2026-09-01','2026-10-01','2026-10-11T11:00:00Z']})
    missing,rechecks=acquisition_targets(frame,now='2026-10-11T12:00:00Z')
    assert missing.whoscored_match_id.tolist()==[2]
    assert rechecks.whoscored_match_id.tolist()==[3]


def test_before_first_match_builds_only_fantrax(monkeypatch,tmp_path):
    run,calls,pubs,_=scenario(monkeypatch,tmp_path,available=0)
    quality=tmp_path/'data/quality/season_2627';quality.mkdir(parents=True,exist_ok=True)
    pd.DataFrame([{'error_count':0}]).to_csv(quality/'live_season_quality_summary.csv',index=False)
    code,report=run(cache_only=True)
    assert code==0 and report['quality']=='PARTIAL' and not pubs
    assert report['models_rebuilt']==['core_build'] and 'understat_products' not in calls
