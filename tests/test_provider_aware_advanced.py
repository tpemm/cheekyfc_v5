import numpy as np
import pandas as pd
import pytest

from analytics.provider_aware import build_player_match,build_player_season,build_team_match,build_team_season
from views.players import overlay_provider_season


def test_player_metric_fallback_preserves_zero_missing_and_provenance():
    us=pd.DataFrame([{"canonical_match_id":"both","canonical_player_id":"p","xg":0.0,"xa":0.2,"shots":1,"key_passes":1,"minutes":90},
                     {"canonical_match_id":"understat","canonical_player_id":"p","xg":0.4,"xa":0.0,"shots":2,"key_passes":0,"minutes":80}])
    bz=pd.DataFrame([{"canonical_match_id":"both","canonical_player_id":"p","identity_status":"MAPPED","xg":0.7,"xa":0.8,"shots":3,"shots_on_target":2,"key_passes":2,"minutes":90},
                     {"canonical_match_id":"bzz","canonical_player_id":"p","identity_status":"MAPPED","xg":0.3,"xa":None,"shots":1,"shots_on_target":1,"key_passes":None,"minutes":30},
                     {"canonical_match_id":"missing","canonical_player_id":"q","identity_status":"MAPPED","xg":None,"xa":None,"shots":0,"shots_on_target":0,"key_passes":0,"minutes":10}])
    shots=pd.DataFrame([{"canonical_match_id":"bzz","canonical_player_id":"p","shot_index":0,"xg":0.3,"xgot":0.4}])
    log=pd.DataFrame([{"canonical_match_id":m,"canonical_player_id":p,"fantrax_player_id":p,"fantrax_period":1} for m,p in (("both","p"),("understat","p"),("bzz","p"),("missing","q"))])
    out=build_player_match(us,bz,shots,log).set_index(["canonical_match_id","canonical_player_id"])
    assert out.loc[("both","p"),"selected_xg"]==0
    assert out.loc[("both","p"),"selected_xg_provider"]=="UNDERSTAT"
    assert out.loc[("bzz","p"),"selected_xg_provider"]=="BZZOIRO"
    assert out.loc[("bzz","p"),"selected_xgot"]==.4
    assert pd.isna(out.loc[("missing","q"),"selected_xg"])
    assert out.loc[("missing","q"),"selected_shots"]==0


def test_unmapped_bzzoiro_player_is_not_selected():
    bz=pd.DataFrame([{"canonical_match_id":"m","canonical_player_id":"p","identity_status":"QUARANTINED","xg":1.0}])
    out=build_player_match(pd.DataFrame(),bz,pd.DataFrame(),pd.DataFrame())
    assert out.empty


def test_player_season_totals_never_blend_providers():
    match=pd.DataFrame([
        {"canonical_match_id":"m1","canonical_player_id":"p","fantrax_player_id":"f","understat_xg":1.0,"understat_xa":.1,"understat_minutes":90,"bzzoiro_xg":2.0,"bzzoiro_xa":.2,"bzzoiro_minutes":90},
        {"canonical_match_id":"m2","canonical_player_id":"p","fantrax_player_id":"f","understat_xg":np.nan,"understat_xa":np.nan,"understat_minutes":np.nan,"bzzoiro_xg":3.0,"bzzoiro_xa":.3,"bzzoiro_minutes":90},
    ])
    _,selected=build_player_season(match);row=selected.iloc[0]
    assert row.xg==5 and row.xg_provider=="BZZOIRO" and row.xg_per90==2.5


def test_player_season_chooses_the_more_complete_single_provider():
    match=pd.DataFrame([
        {"canonical_match_id":"m1","canonical_player_id":"p","understat_xg":.1,"understat_minutes":90,"bzzoiro_xg":.8,"bzzoiro_minutes":90},
        {"canonical_match_id":"m2","canonical_player_id":"p","understat_xg":.2,"understat_minutes":90,"bzzoiro_xg":np.nan,"bzzoiro_minutes":90},
        {"canonical_match_id":"m3","canonical_player_id":"p","understat_xg":.3,"understat_minutes":90,"bzzoiro_xg":np.nan,"bzzoiro_minutes":90},
    ])
    _,selected=build_player_season(match);row=selected.iloc[0]
    assert row.xg_provider=="UNDERSTAT" and row.xg_observations==3 and row.xg==pytest.approx(.6)


def test_player_per90_uses_only_metric_observation_minutes():
    match=pd.DataFrame([
        {"canonical_match_id":"m1","canonical_player_id":"p","fantrax_player_id":"f","bzzoiro_xg":1.0,"bzzoiro_minutes":90},
        {"canonical_match_id":"m2","canonical_player_id":"p","fantrax_player_id":"f","bzzoiro_xg":np.nan,"bzzoiro_minutes":90},
    ])
    provider,selected=build_player_season(match);bz=provider[provider.provider.eq("BZZOIRO")].iloc[0]
    assert bz.xg_observations==1 and bz.xg_minutes==90 and bz.xg_per90==1
    assert selected.iloc[0].xg_per90==1


def test_team_fallback_and_consistent_bzzoiro_season_total():
    us=pd.DataFrame([{"canonical_match_id":"m1","canonical_club_id":"a","opponent_id":"b","xg":1.0,"xga":2.0},
                     {"canonical_match_id":"m1","canonical_club_id":"b","opponent_id":"a","xg":2.0,"xga":1.0}])
    bz=pd.DataFrame([{"canonical_match_id":"m1","club_id":"a","opponent_id":"b","xg":1.1,"xgot":.8,"shots":10,"shots_on_target":4},
                     {"canonical_match_id":"m1","club_id":"b","opponent_id":"a","xg":2.1,"xgot":1.8,"shots":12,"shots_on_target":6},
                     {"canonical_match_id":"m2","club_id":"a","opponent_id":"b","xg":3.0,"xgot":2.0,"shots":15,"shots_on_target":7},
                     {"canonical_match_id":"m2","club_id":"b","opponent_id":"a","xg":.5,"xgot":.2,"shots":5,"shots_on_target":1}])
    match=build_team_match(us,bz);a=match[(match.canonical_match_id=="m1")&(match.club_id=="a")].iloc[0]
    assert a.selected_xg==1 and a.selected_xg_provider=="UNDERSTAT" and a.selected_xga==2
    assert match[match.canonical_match_id.eq("m2")].selected_xg_provider.eq("BZZOIRO").all()
    _,season=build_team_season(match);a=season[season.club_id.eq("a")].iloc[0]
    assert a.xg==4.1 and a.xg_provider=="BZZOIRO" and a.xg_observations==2


def test_player_presentation_retains_understat_and_exposes_selected_source():
    frame=pd.DataFrame([{"fantrax_player_id":"f","current_xg":1.0,"current_xa":.2}])
    provider=pd.DataFrame([{"fantrax_player_id":"f","xg":2.5,"xa":.7,"xg_per90":.5,"xa_per90":.14,
                            "xg_provider":"BZZOIRO","xa_provider":"BZZOIRO","xg_observations":8,"xa_observations":7}])
    row=overlay_provider_season(frame,provider).iloc[0]
    assert row.understat_current_xg==1 and row.current_xg==2.5 and row.xg_provider=="BZZOIRO"
    assert row.current_xgi==3.2 and row.current_xgi_provider=="BZZOIRO"
