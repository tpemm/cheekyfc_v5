"""Partial provider coverage must remain explicit in aggregate products."""
import pandas as pd
from analytics.teams.canonical import aggregate_profile, reciprocal_validation


def test_safe_understat_preserves_soccerdata_provider_registration():
    from fantrax.scraping.scrape_understat_to_csv import SafeUnderstat
    assert SafeUnderstat.__name__=='Understat'
    assert 'ENG-Premier League' in SafeUnderstat.available_leagues()


def test_partial_xg_cannot_be_reported_as_season_total():
    rows=pd.DataFrame([
        dict(club_id='a',canonical_match_id='m1',result='W',team_goals=1,opponent_goals=0,xg=1.2,xga=.4),
        dict(club_id='a',canonical_match_id='m2',result='L',team_goals=0,opponent_goals=1,xg=None,xga=None),
    ])
    result=aggregate_profile(rows,['club_id']).iloc[0]
    assert result.matches==2 and result.understat_matches==1
    assert not result.understat_coverage_complete and pd.isna(result.xg)


def test_absent_xg_is_valid_missingness_but_one_sided_xg_fails():
    rows=pd.DataFrame([
        dict(canonical_match_id='m',club_id='a',opponent_id='b',team_goals=1,opponent_goals=0,xg=float('nan'),xga=float('nan'),home_away='H'),
        dict(canonical_match_id='m',club_id='b',opponent_id='a',team_goals=0,opponent_goals=1,xg=float('nan'),xga=float('nan'),home_away='A'),
    ])
    assert reciprocal_validation(rows).validation_status.eq('PASS').all()
    rows.loc[0,'xg']=1
    assert reciprocal_validation(rows).validation_status.eq('FAIL').all()
