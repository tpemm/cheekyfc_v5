"""Read-only, rendering-independent provider/cohort preparation over Phase 1B/1C."""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
import hashlib
import json
from pathlib import Path

import pandas as pd

from analytics.players.metric_contracts import FIXED_METRICS, finite
from analytics.players.metric_engine import evaluate_player, observation_metric, observation_metrics, make_result, numeric, minute_tier
from analytics.players.windows import WindowScope, WindowSpec, resolve_window, truth
from analytics.players.research_comparison import (
    VERSION, EXPECTED, PROVIDERS, SUCCESS, ComparisonQuery, ComparisonService, MetricEvidence,
    PreparedPopulation, SampleEvidence, default_provider, identities_from_frame,
)
from core.services.data_manager import DataManager
from core.services.season_manager import SeasonManager

RATIO_FIELDS={"sot_rate":("shots_on_target","shots"),"pass_completion_pct":("passes_completed","passes_attempted"),
    "cross_success_pct":("accurate_crosses","cross_attempts"),"dribble_success_pct":("successful_dribbles","dribbles_attempted"),
    "aerial_win_pct":("aerial_wins","aerial_attempts")}


def _core_key(metric):
    if metric.basis in {"Total","Natural"}:return metric.field
    suffix={"Per Start":"per_start","Per Appearance":"per_appearance","Per GW":"per_gw","Per 90":"per_90"}[metric.basis]
    return metric.field+"_"+suffix


def _unavailable(metric,season,scope,reason):
    return make_result(_core_key(metric),season,scope,[],0,qualified=reason)


def _sample(result,core,frame,metric,provider=None,base=None):
    if base is not None and metric.field not in RATIO_FIELDS:
        return replace(base,compatible_minutes=result.denominator if metric.basis=="Per 90" else base.compatible_minutes,
            appearances=result.observed_observations if provider and metric.basis=="Per 90" else base.appearances,
            eligible_periods=result.denominator if metric.basis=="Per GW" else None)
    starts=core.get("starts");appearances=core.get("appearances")
    a=appearances.value if appearances else None
    s=starts.value if starts else None
    mins=result.denominator if metric.basis=="Per 90" else finite(core.get("minutes").value) if core.get("minutes") else None
    count=numeric(frame,"started").gt(0).sum() if metric.basis=="Per Start" else len(frame)
    if provider:
        a=result.observed_observations if metric.basis=="Per 90" else a
    attempts=None;complete_minutes=True
    if metric.field in RATIO_FIELDS:
        first,second=RATIO_FIELDS[metric.field]
        prefix=provider.lower()+"_" if provider else ""
        paired=numeric(frame,prefix+first).notna()&numeric(frame,prefix+second).notna()
        minutes=numeric(frame,prefix+"minutes")
        sources=frame.get("minutes_source",pd.Series("UNVERIFIED",index=frame.index)).fillna("UNVERIFIED").astype(str)
        complete_minutes=bool(minutes[paired].notna().all()) and minute_tier(sources[paired].tolist())!="unverified"
        mask=paired&minutes.notna()
        mins=finite(minutes[mask].sum(min_count=1));a=int(mask.sum());attempts=result.denominator
    scored=int(numeric(frame.loc[frame.get("started",pd.Series(False,index=frame.index)).map(truth)],"fantrax_points").count())
    return SampleEvidence(finite(s),finite(a),finite(mins),result.denominator if metric.basis=="Per GW" else None,
                          finite(attempts),scored,complete_minutes)


def _native_frame(log,supplemental):
    keys=["canonical_match_id","canonical_player_id"]
    if supplemental.empty:return log.copy()
    extras=[c for c in supplemental if c not in log]
    result=log.merge(supplemental[keys+extras],on=keys,how="left",validate="one_to_one")
    # Explicit event-provider facts; preserve existing authority/source fields.
    for field in ("passes_attempted","passes_completed","dribbles_attempted","aerial_attempts","cross_attempts","through_balls","tackles"):
        if field in result and field+"_source" not in result:result[field+"_source"]="WHOSCORED"
    return result


def prepare_population(query,identities,log,weekly,fixtures,periods,status,provider_matches,
                       *,supplemental=None,core_metrics=None,scope=None,source_signature="injected",eligibility_by_player=None,schedule_complete=False):
    """Normalize evidence, delegating every metric calculation to Phase 1C."""
    if query.as_of is None:raise ValueError("Preparation requires an explicit resolved as-of cutoff")
    identity_records=identities_from_frame(identities)
    if scope is None:scope=resolve_window(query.season,query.window,periods,status,fixtures,log,as_of=query.as_of)
    native=_native_frame(log,supplemental if supplemental is not None else pd.DataFrame())
    groups=dict(tuple(native.groupby("fantrax_player_id")))
    weeks=dict(tuple(weekly.groupby("fantrax_player_id")))
    pm=provider_matches.copy()
    if not pm.empty:
        if pm.duplicated(["canonical_match_id","canonical_player_id"]).any():raise ValueError("Duplicate provider player-match")
        pm_groups=dict(tuple(pm.groupby("fantrax_player_id")))
    else:pm_groups={}
    evidence={};preferred={}
    for identity in identity_records:
        pid=identity.player_id
        own=groups.get(pid,native.iloc[:0])
        selected=resolve_window(query.season,query.window,periods,status,fixtures,own,as_of=query.as_of,
            completed_match_ids=log.canonical_match_id.unique()) if query.window.kind in {"appearances","starts","team_matches"} else scope
        frame=own[own.canonical_match_id.isin(selected.match_ids)].copy()
        frame=frame[frame.get("appeared",pd.Series(False,index=frame.index)).map(truth)|frame.get("started",pd.Series(False,index=frame.index)).map(truth)]
        core=core_metrics.get(pid) if core_metrics is not None else None
        if eligibility_by_player is not None and pid in eligibility_by_player:
            from analytics.players.eligibility import resolve_eligibility
            proof=resolve_eligibility(selected,periods,fixtures,own,eligibility_by_player[pid],schedule_complete=schedule_complete)
            if proof.authority=="verified":
                core=evaluate_player(own,weeks.get(pid,weekly.iloc[:0]),selected,fixtures,eligibility=proof.frame(),eligible_periods=proof.periods)
        if core is None:core=evaluate_player(own,weeks.get(pid,weekly.iloc[:0]),selected,fixtures)
        raw_provider=pm_groups.get(pid,pm.iloc[:0])
        if raw_provider.empty:
            paired=frame[["canonical_match_id","canonical_player_id","started","appeared"]].copy()
        else:
            # The expected set is canonical appearances, not provider-reported rows.
            paired=frame[["canonical_match_id","canonical_player_id","started","appeared"]].merge(
                raw_provider.drop(columns=[c for c in ("started","appeared") if c in raw_provider]),
                on=["canonical_match_id","canonical_player_id"],how="left",validate="one_to_one")
        # Prepare all requested provider fields/bases once per player. This calls
        # the same Phase 1C evaluator and avoids repeated wide-frame preparation.
        expected_fields=tuple(sorted({m.field for m in query.metrics if m.field in EXPECTED}))
        expected_bases=tuple(sorted({"Total" if m.basis=="Natural" else m.basis for m in query.metrics if m.field in EXPECTED and m.basis!="Per GW"}))
        provider_results={p:observation_metrics(paired,expected_fields,season=query.season,scope_id=selected.scope_id,bases=expected_bases,provider=p) for p in PROVIDERS} if expected_fields else {}
        missing=[m for m in query.metrics if m.field not in EXPECTED and m.field not in FIXED_METRICS and _core_key(m) not in core and m.basis!="Per GW"]
        extra=observation_metrics(frame,tuple(sorted({m.field for m in missing})),season=query.season,scope_id=selected.scope_id,
            bases=tuple(sorted({"Total" if m.basis=="Natural" else m.basis for m in missing}))) if missing else {}
        base=SampleEvidence(finite(core["starts"].value),finite(core["appearances"].value),finite(core["minutes"].value),
            individual_scored_starts=int(numeric(frame.loc[frame.started.map(truth)],"fantrax_points").count()))
        for metric in query.metrics:
            if metric.field in EXPECTED:
                counts={}
                for provider in PROVIDERS:
                    basis="Total" if metric.basis=="Natural" else metric.basis
                    result=provider_results[provider][(metric.field,basis)] if basis!="Per GW" else _unavailable(metric,query.season,selected.scope_id,"Provider Per GW requires verified eligibility")
                    counts[provider]=result.observed_observations
                    evidence[(pid,metric.key,provider)]=MetricEvidence(result,_sample(result,core,paired,metric,provider,base=base),provider,
                        semantics=f"{metric.field}:{metric.basis}:same-provider-paired-v1")
                preferred[(pid,metric.key)]="BZZOIRO" if counts["BZZOIRO"]>0 and counts["BZZOIRO"]>=counts["UNDERSTAT"] else "UNDERSTAT" if counts["UNDERSTAT"] else "MISSING"
            else:
                key=_core_key(metric)
                result=core.get(key)
                if result is None:
                    basis="Total" if metric.basis=="Natural" else metric.basis
                    result=extra.get((metric.field,basis))
                    if result is None:result=observation_metric(frame,metric.field,season=query.season,scope_id=selected.scope_id,basis=basis) if basis!="Per GW" else _unavailable(metric,query.season,selected.scope_id,"No verified metric-specific period eligibility")
                provider=default_provider(metric)
                semantics=f"{metric.field}:{metric.basis}:v1"
                if metric.field=="ghost_points" and query.season=="2526":semantics="frozen-2526-ghost:"+metric.basis
                evidence[(pid,metric.key,provider)]=MetricEvidence(result,_sample(result,core,frame,metric,base=base),provider,semantics,
                    rule_version="fantrax-2627" if query.season=="2627" else "frozen-2526-unverified")
                preferred[(pid,metric.key)]=provider
    return PreparedPopulation(query,identity_records,evidence,preferred,source_signature,scope.label,scope.scope_id)


def historical_inputs(master,ghost_weekly,supplemental,matches,advanced):
    """All historical IDs; preserve frozen facts, never invoke 2627 scoring rules."""
    master=master.copy();ghost_weekly=ghost_weekly.copy();log=supplemental.copy()
    for frame in (master,ghost_weekly,log):frame["fantrax_player_id"]=frame.fantrax_player_id.astype("string").str.strip("*")
    if master.duplicated(["fantrax_player_id","fantrax_gw"]).any():raise ValueError("Duplicate historical player-period")
    def text(*columns):
        values=pd.Series(pd.NA,index=master.index,dtype="string")
        for column in columns:values=values.combine_first(master[column].astype("string").replace(r"^\s*$",pd.NA,regex=True))
        return values
    names=text("fantrax_player_name","avail_player","mgr_player")
    positions=text("mgr_eligible","avail_position")
    raw_id=master.assign(player_name=names,fantrax_position=positions).sort_values("fantrax_gw")
    ids=raw_id.groupby("fantrax_player_id",as_index=False).agg(player_name=("player_name","last"),fantrax_position=("fantrax_position","last"))
    weekly=pd.DataFrame({"fantrax_player_id":master.fantrax_player_id,"period":master.fantrax_gw,
        "fantasy_points":numeric(master,"mgr_fantasy_points").combine_first(numeric(master,"avail_fpts")),
        "appearance":numeric(master,"mgr_gp"),"start":numeric(master,"mgr_gs"),"minutes":numeric(master,"mgr_min")})
    ghost=ghost_weekly[["fantrax_player_id","fantrax_gw","ghost_points","is_rostered"]].rename(columns={"fantrax_gw":"period"})
    if ghost.duplicated(["fantrax_player_id","period"]).any():raise ValueError("Duplicate historical Ghost period")
    ghost["ghost_points"]=numeric(ghost,"ghost_points").where(ghost.is_rostered.map(truth))
    weekly=weekly.merge(ghost.drop(columns="is_rostered"),on=["fantrax_player_id","period"],how="left",validate="one_to_one")
    weekly["ghost_points_source"]="FROZEN_HISTORICAL"
    weekly["minutes_source"]="FANTRAX_HISTORICAL_EXACT_PERIOD"
    log["appeared"]=log.started.map(truth)|numeric(log,"rating").notna()
    log=log[log.appeared].copy()
    log["season"]="2526";log["ghost_points_source"]="FROZEN_HISTORICAL"
    # Supplemental minutes combine sources. Recover explicit native minutes by
    # canonical keys rather than assuming that column belongs to Understat.
    keys=["canonical_match_id","canonical_player_id"]
    native=advanced[keys+["minutes","understat_minutes","xg","xa"]].copy()
    if native.duplicated(keys).any():raise ValueError("Duplicate historical native player-match")
    log=log.drop(columns="minutes").merge(native[keys+["minutes"]],on=keys,how="left",validate="one_to_one")
    log["minutes_source"]="WHOSCORED_EXACT_HISTORICAL_PLAYER_MATCH"
    log["successful_dribbles"]=numeric(log,"dribbles_successful")
    log["xg_provider"]="UNDERSTAT";log["xa_provider"]="UNDERSTAT"
    fixture=matches.rename(columns={"canonical_match_id":"match_id"}).copy()
    assignments=log[["canonical_match_id","fantrax_period"]].drop_duplicates()
    if assignments.canonical_match_id.duplicated().any():raise ValueError("Conflicting frozen historical periods")
    fixture["fantrax_period"]=fixture.match_id.map(assignments.set_index("canonical_match_id").fantrax_period)
    fixture["kickoff_time"]=pd.to_datetime(fixture.date,utc=True).astype(str)
    fixture["completed"]=True
    if fixture.fantrax_period.isna().any():raise ValueError("Historical fixture period unavailable")
    counts=pd.concat([fixture[["match_id","fantrax_period",side]].rename(columns={side:"club_id"}) for side in ("home_club_id","away_club_id")]).groupby(["club_id","fantrax_period"]).match_id.nunique()
    safe=pd.Series([counts.get((c,p),0)==1 for c,p in zip(log.club_id,log.fantrax_period)],index=log.index)
    player_count=log.groupby(["fantrax_player_id","fantrax_period"]).canonical_match_id.transform("nunique")
    safe &= player_count.eq(1)
    log["attribution_status"]=safe.map({True:"EXACT_SINGLE_FIXTURE_PERIOD",False:"AMBIGUOUS_MULTI_FIXTURE_PERIOD"})
    detail=weekly[["fantrax_player_id","period","minutes"]].rename(columns={"period":"fantrax_period","minutes":"_historical_minutes"})
    log=log.merge(detail,on=["fantrax_player_id","fantrax_period"],how="left",validate="many_to_one")
    use=log.attribution_status.eq("EXACT_SINGLE_FIXTURE_PERIOD")&log._historical_minutes.notna()
    log.loc[use,"minutes"]=log.loc[use,"_historical_minutes"]
    log.loc[use,"minutes_source"]="FANTRAX_HISTORICAL_EXACT_PLAYER_MATCH"
    log=log.drop(columns="_historical_minutes")
    # Understat observations already joined by proven match/player keys. No Bzzoiro history is invented.
    provider=log[keys+["fantrax_player_id"]].merge(native[keys+["xg","xa","understat_minutes"]],on=keys,how="left",validate="one_to_one")
    provider=provider.rename(columns={field:"understat_"+field for field in ("xg","xa")})
    periods=pd.DataFrame({"period":sorted(fixture.fantrax_period.astype(int).unique())})
    # These are completion labels for frozen periods, not reconstructed official boundaries.
    last=pd.to_datetime(fixture.kickoff_time,utc=True).max()+pd.Timedelta(days=1)
    periods["period_end"]=last.isoformat()
    status=periods[["period"]].assign(finalized=True,retrieved_at=last.isoformat())
    return ids,log,weekly,fixture,periods,status,provider,last


def source_paths(root,season):
    root=Path(root)
    if season=="2627":
        from core.services.player_metrics import metric_paths
        return (*metric_paths(root),root/"data/models/season_2627/live_player_analytics_2627.csv",root/"data/models/season_2627/advanced/supplemental_player_match_2627.csv")
    if season=="2526":return (root/"data/seasons/2526/processed/master_player_weekly_2526.csv",
        root/"data/seasons/2526/analytics_views/ghost_points_player_weekly.csv",
        root/"data/models/season_2526/advanced/supplemental_player_match_2526.csv",
        root/"data/models/season_2526/advanced/whoscored_match_2526.csv",
        root/"data/models/season_2526/advanced/advanced_player_match_2526.csv")
    raise ValueError("Unsupported comparison season")


def _resolved_query(root,query):
    stamp=pd.to_datetime(query.as_of,utc=True) if query.as_of is not None else pd.Timestamp.now(tz="UTC")
    if query.season=="2526":return replace(query,as_of=stamp.floor("D").isoformat())
    root=Path(root)
    periods=pd.read_csv(root/"data/reference/fantrax_scoring_periods_2627.csv")
    fixtures=pd.read_csv(root/"data/models/season_2627/team_matches_2627.csv")
    status=pd.read_csv(root/"data/quality/season_2627/weekly_period_status_2627.csv")
    events=pd.concat([pd.to_datetime(periods.period_end,utc=True),pd.to_datetime(fixtures.kickoff_time,utc=True),pd.to_datetime(status.retrieved_at,utc=True)],ignore_index=True).dropna()
    past=events[events.le(stamp)]
    cutoff=past.max() if len(past) else pd.Timestamp("1900-01-01",tz="UTC")
    return replace(query,as_of=cutoff.isoformat())


@lru_cache(maxsize=4)
def _historical_cached(root,signatures):
    root=Path(root)
    manager=DataManager(season_manager=SeasonManager(project_root=root,config_path=root/"config/seasons.json"))
    master=manager.load_frame("master_player_weekly","2526","snapshot").data
    return historical_inputs(master,*(pd.read_csv(path,low_memory=False) for path in source_paths(root,"2526")[1:]))


def historical_research_inputs(root):
    """Internal cached normalized frozen facts shared by metrics and period tiles."""
    root=Path(root).resolve();paths=source_paths(root,"2526")
    signatures=tuple((str(path),path.stat().st_mtime_ns,path.stat().st_size) for path in (*paths,Path(__file__)))
    return _historical_cached(str(root),signatures)


@lru_cache(maxsize=12)
def _prepare_cached(root,query,signatures):
    root=Path(root)
    manager=DataManager(season_manager=SeasonManager(project_root=root,config_path=root/"config/seasons.json"))
    signature=hashlib.sha256(json.dumps(signatures).encode()).hexdigest()[:24]
    if query.season=="2526":
        inputs=historical_research_inputs(root)
        ids,log,weekly,fixtures,periods,status,provider,last=inputs
        if pd.to_datetime(query.as_of,utc=True)<last:raise ValueError("Frozen historical snapshot cannot support intraseason point-in-time claims")
        return ComparisonService(prepare_population(query,ids,log,weekly,fixtures,periods,status,provider,source_signature=signature))
    from core.services.player_metrics import load_metric_window,summarize_window
    from core.services.player_period_research import load_research
    model=root/"data/models/season_2627"
    ids=manager.load_frame("live_player_analytics","2627","working").data
    fixtures=pd.read_csv(model/"team_matches_2627.csv")
    periods=pd.read_csv(root/"data/reference/fantrax_scoring_periods_2627.csv")
    status=pd.read_csv(root/"data/quality/season_2627/weekly_period_status_2627.csv")
    provider=manager.load_frame("provider_player_match","2627","working").data
    supplemental=manager.load_frame("supplemental_player_match","2627","working").data
    if query.window.kind in {"season","last_gws"}:
        label="Season" if query.window.kind=="season" else f"Last {query.window.n}"
        _,log,weekly,core,scope=load_metric_window(root,label,as_of=query.as_of)
    else:
        log,_=load_research(root)
        weekly=manager.load_frame("current_player_weekly","2627","working").data
        _,_,_,core,scope=summarize_window(log,weekly,fixtures,periods,status,provider,query.window,as_of=query.as_of)
    return ComparisonService(prepare_population(query,ids,log,weekly,fixtures,periods,status,provider,
        supplemental=supplemental,core_metrics=core,scope=scope,source_signature=signature))


def load_comparison_service(root,query=ComparisonQuery()):
    """Preparation is cached independently of selected IDs, filters and rendering."""
    root=Path(root).resolve();query=_resolved_query(root,query)
    code_root=Path(__file__).resolve().parents[2]
    codes=(Path(__file__),code_root/"analytics/players/research_comparison.py",code_root/"analytics/players/metric_contracts.py",code_root/"analytics/players/metric_engine.py",code_root/"analytics/players/windows.py",code_root/"core/services/player_metrics.py",code_root/"config/seasons.json")
    scoring=(root/"config/fantrax_scoring_2627.json",) if query.season=="2627" else ()
    paths=(*source_paths(root,query.season),*codes,*scoring)
    signatures=tuple((str(path),path.stat().st_mtime_ns,path.stat().st_size) for path in paths)
    return _prepare_cached(str(root),query,signatures)


def comparison_cache_info():return _prepare_cached.cache_info()


def clear_comparison_cache():_prepare_cached.cache_clear()
