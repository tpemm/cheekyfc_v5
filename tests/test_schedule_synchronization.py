"""Offline schedule safety regressions; all writes are pytest temporary products."""
import json
from pathlib import Path

import pandas as pd
import pytest

from analytics.teams.schedule_sync import reconcile, utc, require_reconciled, validate_payload_schedule
from integrations.schedule_sources import acquire_schedules, payload_observations
from integrations.whoscored.live_refresh import build_live_manifest

NOW='2026-09-21T23:00:00Z'
OLD='2026-09-19T14:00:00+00:00'
NEW='2026-09-20T13:00:00+00:00'


def fixture(**changes):
    row=dict(match_id='soccerdata:sofascore:1',provider_match_id=1,whoscored_match_id=10,
             home_club_id='leeds_united',away_club_id='crystal_palace',kickoff_time=OLD,
             date=OLD[:10],status='scheduled',completed=False,round=5,fantrax_period=5)
    row.update(changes)
    return pd.DataFrame([row])


def periods():
    return pd.DataFrame([dict(period=5,period_start='2026-09-18T00:00:00Z',period_end='2026-09-19T23:59:59Z'),
                         dict(period=6,period_start='2026-09-20T00:00:00Z',period_end='2026-09-28T00:00:00Z')])


def observation(source='sofascore',**changes):
    row=dict(canonical_match_id='soccerdata:sofascore:1',provider_match_id=1 if source=='sofascore' else 10,
             source=source,kind='schedule',observed_at=NOW,validated=True,kickoff=NEW,
             home_club_id='leeds_united',away_club_id='crystal_palace',status='scheduled')
    row.update(changes)
    return row


def run(rows, f=None, history=None):
    return reconcile(f if f is not None else fixture(),pd.DataFrame(rows),periods(),now=NOW,history=history)


def test_accepted_revision_preserves_identity_original_round_and_moves_period():
    rows=[observation(),observation('whoscored')]
    out,h=run(rows)
    r=out.iloc[0]
    assert r.match_id==fixture().iloc[0].match_id and r.original_kickoff_time==OLD
    assert r.kickoff_time==NEW and r.date=='2026-09-20' and r['round']==5 and r.fantrax_period==6
    again,h2=run(rows,out,h)
    assert again.iloc[0].original_kickoff_time==OLD and len(h2)==len(h)==1
    assert h.iloc[0].decision=='ACCEPTED_RESCHEDULE'


def test_primary_and_payload_accept_but_payload_alone_never_does():
    payload=observation('whoscored',kind='payload',completed=True)
    out,h=run([payload]);assert out.iloc[0].schedule_state=='SCHEDULE_DISAGREEMENT' and out.iloc[0].kickoff_time==OLD
    out,_=run([observation(),payload]);assert out.iloc[0].kickoff_time==NEW
    _,h2=run([payload],history=h);assert len(h2)==len(h)


def test_same_provider_copies_not_independent():
    out,_=run([observation(),observation(evidence_path='second-cache')])
    assert out.iloc[0].schedule_state=='SCHEDULE_DISAGREEMENT'


@pytest.mark.parametrize('change,state',[
    ({'home_club_id':'everton'},'IDENTITY_CONFLICT'),
    ({'provider_match_id':999},'PROVIDER_REMAP_REQUIRED'),
    ({'observed_at':'2026-07-01T00:00:00Z'},'STALE')])
def test_conflicts_preserve_accepted_kickoff(change,state):
    out,_=run([observation(**change)])
    assert out.iloc[0].schedule_state==state and out.iloc[0].kickoff_time==OLD


def test_ambiguous_pair_rejected():
    f=pd.concat([fixture(),fixture(match_id='soccerdata:sofascore:2')])
    with pytest.raises(ValueError,match='Ambiguous'):
        run([observation(canonical_match_id=None)],f)


def test_manifest_retains_id_and_flags_conflict():
    f=fixture();provider=pd.DataFrame([dict(whoscored_match_id=99,kickoff=OLD,home_club_id='leeds_united',away_club_id='crystal_palace')])
    previous=pd.DataFrame([dict(canonical_match_id=f.iloc[0].match_id,whoscored_match_id=10)])
    r=build_live_manifest(f,existing=previous,provider_schedule=provider,now=NOW).iloc[0]
    assert r.whoscored_match_id==10 and r.resolution_status=='PROVIDER_REMAP_REQUIRED'


def test_rescheduled_text_cannot_bypass_date_check():
    with pytest.raises(ValueError,match='date mismatch'):
        validate_payload_schedule({'startDate':'2026-09-20T00:00:00'},dict(kickoff=OLD,resolution_method='provider kickoff rescheduled'))


def test_local_timezone_dst_and_date_boundary():
    assert utc('2026-09-20T14:00:00','Europe/London')==NEW
    assert utc('2026-12-20T14:00:00','Europe/London')=='2026-12-20T14:00:00+00:00'
    validate_payload_schedule({'startDate':'2026-09-20T00:00:00','startTime':'2026-09-20T00:30:00'},dict(kickoff='2026-09-19T23:30:00Z'))
    with pytest.raises(Exception):utc('2026-03-29T01:30:00','Europe/London')


def test_postponement_and_double_gameweek():
    out,_=run([observation(kickoff=None,status='postponed'),observation('whoscored',kickoff=None,status='postponed')])
    assert out.iloc[0].schedule_state=='POSTPONED_TBD' and pd.isna(out.iloc[0].kickoff_time)
    f=pd.concat([fixture(),fixture(match_id='soccerdata:sofascore:2',provider_match_id=2,whoscored_match_id=20)])
    rows=[observation(),observation('whoscored'),observation(canonical_match_id='soccerdata:sofascore:2',provider_match_id=2),observation('whoscored',canonical_match_id='soccerdata:sofascore:2',provider_match_id=20)]
    out,_=run(rows,f);assert out.fantrax_period.tolist()==[6,6]


def test_cache_only_no_acquisition_no_writes(tmp_path):
    def forbidden(*args):raise AssertionError('network forbidden')
    out,meta=acquire_schedules(tmp_path,fresh=False,now=NOW,sofa_fetch=forbidden,ws_fetch=forbidden)
    assert out.empty and meta['status']=='STALE' and not list(tmp_path.iterdir())


def test_explicit_fresh_bypasses_existing_cache_and_preserves_it(tmp_path,monkeypatch):
    import scripts.refresh_soccerdata_team_context as helper
    root=Path(__file__).resolve().parents[1]
    raw=pd.read_csv(root/'data/raw/soccerdata/coverage_2627/sofascore/sofascore__read_schedule.csv')
    cache=tmp_path/'coverage_2627/sofascore/sofascore__read_schedule.csv';cache.parent.mkdir(parents=True);raw.to_csv(cache,index=False)
    before=cache.read_bytes();calls=[]
    monkeypatch.setattr(helper,'RAW',tmp_path)
    def fetch(path):calls.append(path);return raw
    helper.schedule(cache_only=True,fetch=lambda p:pytest.fail('cache-only fetched'))
    helper.schedule(cache_only=False,fresh=True,fetch=fetch)
    assert len(calls)==1 and cache.read_bytes()==before


def test_failed_refresh_preserves_foundation(tmp_path,monkeypatch):
    from scripts.sync_fixture_schedule import synchronize
    import core.services.machine_role as roles
    monkeypatch.setattr(roles,'require_commissioner_writer',lambda *a:None)
    model=tmp_path/'data/models/season_2627';model.mkdir(parents=True)
    reference=tmp_path/'data/reference';reference.mkdir(parents=True)
    path=model/'team_matches_2627.csv';fixture().drop(columns='whoscored_match_id').to_csv(path,index=False);before=path.read_bytes()
    pd.DataFrame([dict(canonical_match_id=fixture().iloc[0].match_id,whoscored_match_id=10)]).to_csv(reference/'whoscored_season_manifest_2627.csv',index=False)
    league=tmp_path/'data/raw/fantrax/2627/league';league.mkdir(parents=True)
    (league/'league_metadata_2627_latest.json').write_text(json.dumps({'scoringPeriods':[]}))
    def fail(*a,**kw):raise RuntimeError('source unavailable')
    report=synchronize(tmp_path,fresh=True,apply=True,now=NOW,acquisition=fail)
    assert report['status']=='BLOCKED' and path.read_bytes()==before
    assert not (reference/'fixture_schedule_history_2627.csv').exists()


def test_dependency_gate_and_pipeline_order():
    with pytest.raises(ValueError,match='synchronization'):require_reconciled(fixture(),now=NOW)
    code=(Path(__file__).resolve().parents[1]/'scripts/weekly_commissioner_refresh.py').read_text()
    assert code.index("'sync_fixture_schedule.py'") < code.index("('core_build'")
    assert "if schedule_done.returncode:" in code and "return 2" in code


@pytest.mark.parametrize('mid,old,new',[(1983558,'2026-08-29','2026-08-31'),(1983600,'2026-09-12','2026-09-14'),(1983581,'2026-09-19','2026-09-20'),(1983583,'2026-09-19','2026-09-20')])
def test_historical_dates_need_qualified_evidence(mid,old,new):
    f=fixture(whoscored_match_id=mid,kickoff_time=old+'T14:00:00Z',date=old)
    out,h=run([observation('whoscored',provider_match_id=mid,kind='payload',completed=True,kickoff=new+'T13:00:00Z')],f)
    assert out.iloc[0].schedule_state=='SCHEDULE_DISAGREEMENT'
    assert out.iloc[0].date==old and h.iloc[0].decision=='SCHEDULE_DISAGREEMENT'


def test_forest_navigation_failure_is_not_payload_evidence(tmp_path):
    p=tmp_path/'data/raw/whoscored/2627/poc/match_1983587';p.mkdir(parents=True)
    (p/'metadata.json').write_text(json.dumps({'error_type':'ProtocolError','phase':'navigation'}))
    manifest=pd.DataFrame([dict(canonical_match_id='soccerdata:sofascore:16363869',whoscored_match_id=1983587)])
    assert payload_observations(tmp_path,manifest).empty


def test_apply_twice_is_idempotent_and_does_not_acquire(tmp_path,monkeypatch):
    from scripts.sync_fixture_schedule import synchronize
    import core.services.machine_role as roles
    monkeypatch.setattr(roles,'require_commissioner_writer',lambda *a:None)
    model=tmp_path/'data/models/season_2627';model.mkdir(parents=True)
    reference=tmp_path/'data/reference';reference.mkdir(parents=True)
    f=fixture(competition='Premier League',competition_type='league',home_club='Leeds',away_club='Palace')
    f.drop(columns='whoscored_match_id').to_csv(model/'team_matches_2627.csv',index=False)
    pd.DataFrame([dict(canonical_match_id=f.iloc[0].match_id,whoscored_match_id=10)]).to_csv(reference/'whoscored_season_manifest_2627.csv',index=False)
    league=tmp_path/'data/raw/fantrax/2627/league';league.mkdir(parents=True)
    (league/'league_metadata_2627_latest.json').write_text(json.dumps({'scoringPeriods':[dict(number=r.period,startDate=r.period_start,endDate=r.period_end) for r in periods().itertuples()]}))
    def cached(*a,**kw):
        assert not kw['fresh']
        return pd.DataFrame([observation(),observation('whoscored')]),{'status':'ACQUIRED'}
    first=synchronize(tmp_path,apply=True,now=NOW,acquisition=cached)
    assert first['status']=='CURRENT',first
    old=(reference/'fixture_schedule_history_2627.csv').read_bytes()
    second=synchronize(tmp_path,apply=True,now=NOW,acquisition=cached)
    assert second['status']=='CURRENT',second
    assert (reference/'fixture_schedule_history_2627.csv').read_bytes()==old
    accepted=pd.read_csv(model/'team_matches_2627.csv')
    assert accepted.iloc[0].kickoff_time==NEW and accepted.iloc[0].original_kickoff_time==OLD


def test_payload_cache_validator_uses_same_strict_rule(tmp_path):
    import hashlib
    from integrations.whoscored.controller import validate_cache
    target=tmp_path/'match_10';target.mkdir()
    raw=json.dumps(dict(home={'name':'Leeds'},away={'name':'Crystal Palace'},events=[{'id':1}],startDate='2026-09-20T00:00:00',startTime='2026-09-20T14:00:00')).encode()
    (target/'raw_match.json').write_bytes(raw)
    (target/'metadata.json').write_text(json.dumps(dict(whoscored_match_id=10,checksum=hashlib.sha256(raw).hexdigest())))
    row=dict(whoscored_match_id=10,home_club_id='leeds_united',away_club_id='crystal_palace',date='2026-09-19',kickoff=OLD,resolution_method='rescheduled')
    assert not validate_cache(tmp_path,row)['cache_valid']
    row.update(kickoff=NEW,date='2026-09-20',schedule_state='ACCEPTED_RESCHEDULE')
    assert validate_cache(tmp_path,row)['cache_valid']


def test_current_source_disagreement_and_stale_guard():
    out,_=run([observation(),observation('whoscored',kickoff=OLD)])
    assert out.iloc[0].schedule_state=='SCHEDULE_DISAGREEMENT'
    with pytest.raises(ValueError):require_reconciled(out,now=NOW)
    out,_=run([observation(),observation('whoscored')])
    with pytest.raises(ValueError):require_reconciled(out,now='2026-09-25T00:00:00Z')


def test_understat_core_period_uses_accepted_kickoff(tmp_path):
    from fantrax.live.understat_live import load_cached_understat
    pd.DataFrame([dict(game_id=7,home_team='Leeds',away_team='Crystal Palace')]).to_csv(tmp_path/'understat_schedule_2627_ENG-Premier_League.csv',index=False)
    pd.DataFrame([dict(game_id=7,player_id=10,kickoff_datetime=OLD,player_name='Player',team_name='Leeds',minutes=90,goals=0,assists=0,shots=0,key_passes=0,yellow_cards=0,red_cards=0,xg=0,xa=0)]).to_csv(tmp_path/'understat_player_match_stats_2627_ENG-Premier_League.csv',index=False)
    registry=pd.DataFrame([dict(understat_player_id='10',registry_player_id='r',fantrax_player_id='p',canonical_name='Player')])
    result,_=load_cached_understat(tmp_path,periods(),registry,canonical_fixtures=fixture(kickoff_time=NEW))
    assert result.iloc[0].period==6


def test_fresh_calendar_snapshots_and_evidence_integrity(tmp_path):
    root=Path(__file__).resolve().parents[1]
    ref=tmp_path/'data/reference';ref.mkdir(parents=True)
    (ref/'premier_league_clubs_2627.csv').write_bytes((root/'data/reference/premier_league_clubs_2627.csv').read_bytes())
    sofa=pd.read_csv(root/'data/raw/soccerdata/coverage_2627/sofascore/sofascore__read_schedule.csv')
    manifest=pd.read_csv(root/'data/reference/whoscored_season_manifest_2627.csv')
    ws=manifest[['whoscored_match_id','kickoff','home_club_id','away_club_id']]
    calls=[]
    def sofa_fetch(path):calls.append('sofascore');return sofa
    def ws_fetch(path):calls.append('whoscored');return ws
    observations,meta=acquire_schedules(tmp_path,fresh=True,now=NOW,sofa_fetch=sofa_fetch,ws_fetch=ws_fetch)
    assert len(observations)==760 and calls==['sofascore','whoscored']
    restored,_=acquire_schedules(tmp_path,fresh=False,now=NOW)
    assert len(restored)==760
    path=tmp_path/meta['observations_path'];path.write_text('tampered')
    with pytest.raises(ValueError,match='hash mismatch'):acquire_schedules(tmp_path,fresh=False,now=NOW)


def test_smart_refresh_does_not_rebuild_through_schedule_failure():
    from core.services.smart_refresh import build_smart_refresh_plan
    plan=build_smart_refresh_plan(source_plan={'schedule_sync':'BLOCKED','model_rebuild_required':True})
    assert plan.desktop_acquisition_required


def test_unchanged_check_has_readable_empty_history(tmp_path):
    out,history=run([observation(kickoff=OLD),observation('whoscored',kickoff=OLD)])
    assert history.empty and out.iloc[0].schedule_state=='CURRENT'
    path=tmp_path/'history.csv';history.to_csv(path,index=False)
    loaded=pd.read_csv(path)
    _,again=run([observation(kickoff=OLD),observation('whoscored',kickoff=OLD)],out,loaded)
    assert again.empty


def test_reviewed_official_reschedule_is_audited_and_stale_evidence_expires():
    official=observation('official_newcastle')
    out,history=run([official])
    assert out.iloc[0].kickoff_time==NEW
    assert history.iloc[0].acceptance_rule=='reviewed official club reschedule announcement'
    stale=dict(official,observed_at='2026-08-01T00:00:00Z')
    out,_=run([stale])
    assert out.iloc[0].kickoff_time==OLD
    out,_=run([official,observation(kickoff=OLD)])
    assert out.iloc[0].schedule_state=='SCHEDULE_DISAGREEMENT'
