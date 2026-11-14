from pathlib import Path
import pandas as pd
import pytest
from analytics.teams.fixtures import alias_map
from scripts.build_whoscored_live_products import resolve_player_map
from fantrax.live.player_participation import participation_gates, build_player_match_participation

ROOT=Path(__file__).resolve().parents[1]

def perfect(n):
    matches=pd.DataFrame([dict(canonical_match_id=f'm{i}',home_club_id='a',away_club_id='b') for i in range(n)])
    rows=pd.DataFrame([dict(canonical_match_id=f'm{i}',club_id=c,whoscored_player_id=f'{c}{j}',canonical_player_id=f'{c}{j}',whoscored_player_name=f'{c}{j}',started=True) for i in range(n) for c in ['a','b'] for j in range(11)])
    return matches,rows

@pytest.mark.parametrize('n',[1,10,17,40])
def test_dynamic_perfect(n):
    m,l=perfect(n);g=participation_gates(l,m,l)
    assert g['expected_starters']==n*22 and g['expected_club_match_groups']==n*2
    assert g['provider_lineup_gate_pass'] and g['mapped_participation_gate_pass']

def test_missing_group_and_ten_starters():
    m,l=perfect(2)
    for bad in [l.iloc[1:],l[~(l.canonical_match_id.eq('m0')&l.club_id.eq('a'))]]:
        g=participation_gates(bad,m,bad)
        assert not g['provider_lineup_gate_pass']
        assert g['provider_deficient_groups'][0]['starters'] in [0,10]

def test_unresolved_starter_separates_gates():
    m,l=perfect(2);l.loc[0,'canonical_player_id']=None
    g=participation_gates(l,m,l.iloc[1:])
    assert g['provider_lineup_gate_pass'] and not g['mapped_participation_gate_pass']
    assert g['missing_mapped_starters']==1
    assert g['missing_starter_observations'][0]['whoscored_player_id']=='a0'

def test_duplicates_remain_invalid():
    m,l=perfect(1);bad=pd.concat([l,l.iloc[:1]])
    g=participation_gates(bad,m,bad)
    assert g['duplicate_player_match'] and not g['starter_gate_pass']
    with pytest.raises(ValueError,match='Duplicate canonical'):
        build_player_match_participation(bad,m,pd.DataFrame(),pd.DataFrame(),pd.DataFrame())

def cached():
    model=ROOT/'data/models/season_2627'
    def read(name):return pd.read_csv(model/name,low_memory=False)
    return model,read('advanced/whoscored_lineup_2627.csv'),read('current_player_weekly_2627.csv'),read('premier_league_clubs_2627.csv'),pd.read_csv(ROOT/'data/reference/whoscored_player_identity.csv')

def test_current_three_identities_and_all_starters():
    model,l,w,c,i=cached()
    assert alias_map(c)['not']==alias_map(c)['nfo']=='nottingham_forest'
    mapping,added=resolve_player_map(l,w,c,i)
    by=pd.concat([i,added],ignore_index=True).drop_duplicates('whoscored_player_id',keep='last').set_index('whoscored_player_id')
    for ws,ft in [(262856,'0785g'),(443663,'078j4'),(301455,'05n3v')]:
        assert by.loc[ws,'fantrax_player_id']==ft
    l['canonical_player_id']=l.whoscored_player_id.map(mapping)
    p=build_player_match_participation(l,pd.read_csv(model/'advanced/whoscored_match_2627.csv'),w,pd.read_csv(model/'understat_player_match_2627.csv'),pd.concat([i,added],ignore_index=True))
    g=participation_gates(l,pd.read_csv(model/'advanced/whoscored_match_2627.csv'),p)
    assert g['provider_lineup_gate_pass'] and g['mapped_participation_gate_pass']
    assert g['starter_observations']==22*pd.read_csv(model/'advanced/whoscored_match_2627.csv').canonical_match_id.nunique()
    assert int(p[p.fantrax_period.eq(4)].started.sum())==220

def test_tsimikas_alias_is_id_and_club_specific():
    _,l,w,c,i=cached()
    candidate=l[l.whoscored_player_id.eq(301455)].iloc[:1].copy()
    for field,value in [('whoscored_player_id',999999),('club_id','everton'),('whoscored_player_name','Kostas Other')]:
        bad=candidate.copy();bad[field]=value
        _,added=resolve_player_map(bad,w,c,i)
        assert added.empty


def test_koumas_reviewed_alias_is_id_name_and_club_specific():
    _,l,w,c,i=cached()
    candidate=pd.DataFrame([dict(whoscored_player_id=492374,whoscored_player_name='Lewis Koumas',club_id='liverpool')])
    i=i[~pd.to_numeric(i.whoscored_player_id,errors='coerce').eq(492374)]
    mapping,added=resolve_player_map(candidate,w,c,i)
    assert added.iloc[0].fantrax_player_id=='06do4' and 492374 in mapping
    for field,value in [('whoscored_player_id',999999),('club_id','everton'),('whoscored_player_name','Lewis Other')]:
        bad=candidate.copy();bad[field]=value
        _,added=resolve_player_map(bad,w,c,i)
        assert added.empty
