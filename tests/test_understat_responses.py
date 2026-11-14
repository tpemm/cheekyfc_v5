import json
from types import SimpleNamespace

import pytest

from integrations.understat_responses import ProviderUnavailable, ValidatedUnderstatRequests, validate_response

URL='https://understat.com/getLeagueData/EPL/2026'
GOOD=json.dumps({'dates':[{'id':'1','h':{'id':'1','title':'Arsenal'},'a':{'id':'2','title':'Chelsea'},'datetime':'2026-08-01','isResult':True}], 'players':[], 'teams':{}}).encode()
HTML=b'<html>We will come back soon</html>'


def reader(tmp_path,responses):
    class Reader(ValidatedUnderstatRequests):
        response_headers={}
        no_store=False
        no_cache=False
    obj=Reader();obj.data_dir=tmp_path/'Understat';obj.calls=[];obj.sleeps=[]
    obj.response_sleep=obj.sleeps.append
    responses=iter(responses)
    def get(url,**kwargs):
        obj.calls.append(url)
        response=next(responses)
        if isinstance(response,Exception):raise response
        return SimpleNamespace(status_code=response[0],content=response[1])
    obj._session=SimpleNamespace(get=get)
    return obj,obj.data_dir/'league_1_season_2026.json'


@pytest.mark.parametrize('body,reason',[(HTML,'HTML maintenance response'),(b'','Empty response'),(b'{bad','Malformed JSON'),(b'{}','Invalid or unexpected JSON schema'),(b'[]','Invalid or unexpected JSON schema')])
def test_rejections_preserve_valid_cache(tmp_path,body,reason):
    obj,path=reader(tmp_path,[(200,body)])
    path.parent.mkdir();path.write_bytes(GOOD)
    with pytest.raises(ProviderUnavailable,match=reason):obj._request_api(URL,path,no_cache=True)
    assert path.read_bytes()==GOOD and len(obj.calls)==1 and not obj.sleeps
    evidence=list((tmp_path/'understat_rejected_responses').glob('*.body'))
    assert len(evidence)==1 and evidence[0].read_bytes()==body


def test_valid_cache_hit_and_validated_refresh(tmp_path):
    obj,path=reader(tmp_path,[(200,GOOD)])
    assert obj._request_api(URL,path).read()==GOOD and path.read_bytes()==GOOD
    assert obj._request_api(URL,path).read()==GOOD and len(obj.calls)==1


@pytest.mark.parametrize('status,attempts',[(403,1),(500,2)])
def test_http_failures_bounded(tmp_path,status,attempts):
    obj,path=reader(tmp_path,[(status,b'error')]*attempts)
    with pytest.raises(ProviderUnavailable,match=f'HTTP {status}'):obj._request_api(URL,path)
    assert len(obj.calls)==attempts and len(obj.sleeps)==attempts-1 and not path.exists()


def test_invalid_cache_outage_then_incremental_recovery(tmp_path):
    obj,path=reader(tmp_path,[(200,HTML),(200,HTML),(200,GOOD)])
    path.parent.mkdir();path.write_bytes(HTML)
    historical=path.parent/'match_42.json';historical.write_bytes(b'historical unchanged')
    for _ in range(2):
        with pytest.raises(ProviderUnavailable):obj._request_api(URL,path)
        assert path.read_bytes()==HTML
    assert len(list((tmp_path/'understat_rejected_responses').glob('*.body')))==1
    assert obj._request_api(URL,path).read()==GOOD and path.read_bytes()==GOOD
    assert historical.read_bytes()==b'historical unchanged'
    assert len(obj.calls)==3 and not obj.sleeps


def test_transport_retry_and_recovery(tmp_path):
    obj,path=reader(tmp_path,[OSError('offline'),(200,GOOD)])
    assert obj._request_api(URL,path).read()==GOOD and obj.sleeps==[2]


def test_maintenance_500_does_not_retry(tmp_path):
    obj,path=reader(tmp_path,[(500,HTML)])
    with pytest.raises(ProviderUnavailable):obj._request_api(URL,path)
    assert len(obj.calls)==1


def test_existing_historical_schemas_read_only():
    from pathlib import Path
    base=Path(__file__).resolve().parents[1]/'data/raw/soccerdata/runtime/data/Understat'
    validate_response((base/'leagues.json').read_bytes(),'https://understat.com/getStatData')
    for path in base.glob('match_*.json'):
        validate_response(path.read_bytes(),'https://understat.com/getMatchData/'+path.stem.split('_')[1])


def test_wrapper_reports_preserved_coverage_and_keeps_incremental_flags(tmp_path,monkeypatch,capsys):
    from scripts import refresh_understat_live as wrapper
    from analytics.teams import schedule_sync
    import pandas as pd
    monkeypatch.setattr(wrapper,'ROOT',tmp_path)
    monkeypatch.setattr(wrapper.sys,'argv',['refresh_understat_live.py','--season','2627'])
    monkeypatch.setattr(wrapper,'require_commissioner_writer',lambda *a:None)
    state={'would_acquire':60,'missing_matches':60,'cached_completed_matches':40,'expected_completed_matches':100,'recheck_match_ids':[31180,31181]}
    monkeypatch.setattr(wrapper,'refresh_plan',lambda *a:state)
    monkeypatch.setattr(schedule_sync,'read_sync_guard',lambda *a,**kw:pd.DataFrame([{'home_club_id':'arsenal','away_club_id':'chelsea'}]))
    calls=[]
    def execute(cmd,**kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=75,stderr='',stdout='UNDERSTAT_RESULT='+json.dumps({'status':'PROVIDER_UNAVAILABLE','reason':'HTML maintenance response','endpoint':URL})+'\n')
    monkeypatch.setattr(wrapper.subprocess,'run',execute)
    assert wrapper.main()==75
    result=json.loads((tmp_path/'data/quality/season_2627/understat_acquisition_latest.json').read_text())
    assert result['status']=='PROVIDER_UNAVAILABLE' and result['existing_valid_matches_preserved']==40 and result['missing_matches']==60
    assert len(calls)==1 and '--missing-only' in calls[0] and '--allowed-pairs' in calls[0]
    assert calls[0][calls[0].index('--recheck-match-ids')+1]=='31180,31181'
    assert 'HTML maintenance response' in capsys.readouterr().out
