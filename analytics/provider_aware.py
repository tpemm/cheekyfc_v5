"""Provider-isolated advanced-stat selection and consistent season aggregates."""
from __future__ import annotations

import numpy as np
import pandas as pd

PLAYER_METRICS=("xg","xa","xgot","shots","shots_on_target","key_passes","minutes")
TEAM_METRICS=("xg","xga","xgot","shots","shots_on_target")


def _num(frame:pd.DataFrame,column:str)->pd.Series:
    return pd.to_numeric(frame[column],errors="coerce") if column in frame else pd.Series(np.nan,index=frame.index)


def _unique_player_map(match_log:pd.DataFrame)->pd.DataFrame:
    if match_log.empty:return pd.DataFrame(columns=["canonical_player_id","fantrax_player_id"])
    pairs=match_log[["canonical_player_id","fantrax_player_id"]].dropna().astype(str).drop_duplicates()
    valid=pairs.groupby("canonical_player_id").fantrax_player_id.transform("nunique").eq(1)
    return pairs[valid].drop_duplicates("canonical_player_id")


def build_player_match(understat:pd.DataFrame,bzzoiro:pd.DataFrame,shots:pd.DataFrame,match_log:pd.DataFrame)->pd.DataFrame:
    """Select each player-match metric independently without changing provider facts."""
    keys=["canonical_match_id","canonical_player_id"]
    us=understat[understat.get("canonical_player_id",pd.Series(index=understat.index,dtype=object)).notna()].copy()
    bz=bzzoiro[(bzzoiro.get("canonical_player_id",pd.Series(index=bzzoiro.index,dtype=object)).notna()) &
               bzzoiro.get("identity_status",pd.Series("MAPPED",index=bzzoiro.index)).eq("MAPPED") &
               bzzoiro.get("participated",pd.Series(True,index=bzzoiro.index)).fillna(False).astype(bool)].copy()
    shot=shots[shots.get("canonical_player_id",pd.Series(index=shots.index,dtype=object)).notna()].copy()
    if not shot.empty:
        shot=shot.groupby(keys,as_index=False).agg(bzzoiro_xgot=("xgot",lambda x:pd.to_numeric(x,errors="coerce").sum(min_count=1)),
                                                   bzzoiro_shot_xg=("xg",lambda x:pd.to_numeric(x,errors="coerce").sum(min_count=1)),
                                                   bzzoiro_shot_rows=("shot_index","size"))
    us=us.rename(columns={c:f"understat_{c}" for c in PLAYER_METRICS if c in us})
    bz=bz.rename(columns={c:f"bzzoiro_{c}" for c in PLAYER_METRICS if c in bz})
    keep=lambda frame,prefix:[*keys,*[c for c in frame if c.startswith(prefix)]]
    left=us.reindex(columns=keep(us,"understat_"));right=bz.reindex(columns=keep(bz,"bzzoiro_"))
    if left.empty and right.empty:return pd.DataFrame(columns=[*keys,"fantrax_player_id",*[f"selected_{m}" for m in PLAYER_METRICS]])
    if left.empty:out=right.copy()
    elif right.empty:out=left.copy()
    else:out=left.merge(right,on=keys,how="outer",validate="one_to_one")
    if not shot.empty:out=out.merge(shot,on=keys,how="outer",validate="one_to_one")
    if "bzzoiro_xgot" not in out:out["bzzoiro_xgot"]=np.nan
    player_map=_unique_player_map(match_log)
    out=out.merge(player_map,on="canonical_player_id",how="left",validate="many_to_one")
    context=match_log[[c for c in ("canonical_match_id","canonical_player_id","fantrax_period","date","club_id","opponent_id","venue","player_name") if c in match_log]].drop_duplicates(keys)
    out=out.merge(context,on=keys,how="left",validate="one_to_one")
    for metric in PLAYER_METRICS:
        u=f"understat_{metric}";b=f"bzzoiro_{metric}"
        if u not in out:out[u]=np.nan
        if b not in out:out[b]=np.nan
        out[f"selected_{metric}"]=_num(out,u).combine_first(_num(out,b))
        out[f"selected_{metric}_provider"]=np.select([_num(out,u).notna(),_num(out,b).notna()],["UNDERSTAT","BZZOIRO"],default="MISSING")
    out["selected_xgi"]=_num(out,"selected_xg")+_num(out,"selected_xa")
    out["selected_xgi_provider"]=np.where(out.selected_xg_provider.eq(out.selected_xa_provider),out.selected_xg_provider,"MIXED_MATCH_METRICS")
    out["selection_policy"]="UNDERSTAT_THEN_BZZOIRO_PER_PLAYER_MATCH_METRIC"
    return out.sort_values(keys).reset_index(drop=True)


def _provider_player_season(player_match:pd.DataFrame)->pd.DataFrame:
    rows=[]
    for provider in ("UNDERSTAT","BZZOIRO"):
        prefix=provider.lower()+"_"
        for player,g in player_match.groupby("canonical_player_id"):
            row={"canonical_player_id":player,"provider":provider,"provider_player_matches":int(g[[c for c in (prefix+"xg",prefix+"xa",prefix+"minutes") if c in g]].notna().any(axis=1).sum())}
            minutes=_num(g,prefix+"minutes").sum(min_count=1);row["minutes"]=minutes
            for metric in PLAYER_METRICS[:-1]:
                values=_num(g,prefix+metric);observed=values.notna();total=values.sum(min_count=1);metric_minutes=_num(g,prefix+"minutes")[observed].sum(min_count=1);row[metric]=total;row[f"{metric}_observations"]=int(observed.sum());row[f"{metric}_minutes"]=metric_minutes
                row[f"{metric}_per90"]=total*90/metric_minutes if pd.notna(total) and pd.notna(metric_minutes) and metric_minutes>0 else np.nan
            rows.append(row)
    return pd.DataFrame(rows)


def build_player_season(player_match:pd.DataFrame)->tuple[pd.DataFrame,pd.DataFrame]:
    provider=_provider_player_season(player_match)
    rows=[]
    for player,g in provider.groupby("canonical_player_id"):
        row={"canonical_player_id":player}
        for metric in PLAYER_METRICS[:-1]:
            bz=g[g.provider.eq("BZZOIRO")];us=g[g.provider.eq("UNDERSTAT")]
            bz_count=int(bz[f"{metric}_observations"].iloc[0]) if len(bz) else 0
            us_count=int(us[f"{metric}_observations"].iloc[0]) if len(us) else 0
            # Keep the aggregate single-provider, but do not prefer a source
            # whose usable coverage is smaller. Bzzoiro wins equal coverage.
            chosen=bz if bz_count>0 and bz_count>=us_count else us
            if chosen.empty or int(chosen[f"{metric}_observations"].iloc[0])==0:
                row.update({metric:np.nan,f"{metric}_per90":np.nan,f"{metric}_provider":"MISSING",f"{metric}_observations":0,f"{metric}_minutes":np.nan})
            else:
                c=chosen.iloc[0];row.update({metric:c[metric],f"{metric}_per90":c[f"{metric}_per90"],f"{metric}_provider":c.provider,f"{metric}_observations":int(c[f"{metric}_observations"]),f"{metric}_minutes":c[f"{metric}_minutes"]})
        rows.append(row)
    selected=pd.DataFrame(rows)
    if not selected.empty:selected=selected.merge(_unique_player_map(player_match),on="canonical_player_id",how="left") if "fantrax_player_id" in player_match else selected
    return provider,selected


def build_team_match(understat:pd.DataFrame,bzzoiro:pd.DataFrame)->pd.DataFrame:
    keys=["canonical_match_id","club_id"]
    us=understat.rename(columns={"canonical_club_id":"club_id",**{c:f"understat_{c}" for c in ("xg","xga") if c in understat}}).copy()
    bz=bzzoiro.copy()
    opponent=bz[["canonical_match_id","club_id","xg"]].rename(columns={"club_id":"opponent_id","xg":"bzzoiro_xga"})
    bz=bz.merge(opponent,on=["canonical_match_id","opponent_id"],how="left",validate="one_to_one")
    bz=bz.rename(columns={c:f"bzzoiro_{c}" for c in ("xg","xg_estimated","xgot","shots","shots_on_target") if c in bz})
    ucols=[*keys,"opponent_id",*[c for c in us if c.startswith("understat_")]]
    bcols=[*keys,"opponent_id",*[c for c in bz if c.startswith("bzzoiro_")]]
    out=us.reindex(columns=ucols).merge(bz.reindex(columns=bcols),on=keys,how="outer",suffixes=("_understat_context","_bzzoiro_context"),validate="one_to_one")
    out["opponent_id"]=out.get("opponent_id_understat_context").combine_first(out.get("opponent_id_bzzoiro_context"))
    for metric in TEAM_METRICS:
        u=f"understat_{metric}";b=f"bzzoiro_{metric}"
        if u not in out:out[u]=np.nan
        if b not in out:out[b]=np.nan
        out[f"selected_{metric}"]=_num(out,u).combine_first(_num(out,b))
        out[f"selected_{metric}_provider"]=np.select([_num(out,u).notna(),_num(out,b).notna()],["UNDERSTAT","BZZOIRO"],default="MISSING")
    out["selected_xg_diff"]=_num(out,"selected_xg")-_num(out,"selected_xga")
    out["selection_policy"]="UNDERSTAT_THEN_BZZOIRO_PER_TEAM_MATCH_METRIC"
    return out.drop(columns=[c for c in out if c.endswith("_context")]).sort_values(keys).reset_index(drop=True)


def build_team_season(team_match:pd.DataFrame)->tuple[pd.DataFrame,pd.DataFrame]:
    provider_rows=[]
    for provider in ("UNDERSTAT","BZZOIRO"):
        prefix=provider.lower()+"_"
        for club,g in team_match.groupby("club_id"):
            row={"club_id":club,"provider":provider}
            for metric in TEAM_METRICS:
                values=_num(g,prefix+metric);row[metric]=values.sum(min_count=1);row[f"{metric}_observations"]=int(values.notna().sum())
                row[f"{metric}_per_match"]=values.mean()
            row["provider_matches"]=int(g[[prefix+"xg",prefix+"xga"]].notna().any(axis=1).sum())
            provider_rows.append(row)
    provider=pd.DataFrame(provider_rows);selected=[]
    for club,g in provider.groupby("club_id"):
        row={"club_id":club}
        for metric in TEAM_METRICS:
            bz=g[g.provider.eq("BZZOIRO")];us=g[g.provider.eq("UNDERSTAT")]
            bz_count=int(bz[f"{metric}_observations"].iloc[0]) if len(bz) else 0
            us_count=int(us[f"{metric}_observations"].iloc[0]) if len(us) else 0
            chosen=bz if bz_count>0 and bz_count>=us_count else us
            if chosen.empty or int(chosen[f"{metric}_observations"].iloc[0])==0:row.update({metric:np.nan,f"{metric}_per_match":np.nan,f"{metric}_provider":"MISSING",f"{metric}_observations":0})
            else:
                c=chosen.iloc[0];row.update({metric:c[metric],f"{metric}_per_match":c[f"{metric}_per_match"],f"{metric}_provider":c.provider,f"{metric}_observations":int(c[f"{metric}_observations"])})
        selected.append(row)
    return provider,pd.DataFrame(selected)
