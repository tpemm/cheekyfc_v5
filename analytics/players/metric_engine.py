"""Coverage-aware player metrics over reconciled match facts and official periods.

This module has no Streamlit, filesystem, acquisition, or event-loading dependency.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
import math

import numpy as np
import pandas as pd

from analytics.players.metric_contracts import MetricResult, finite
from analytics.players.windows import truth, eligible_team_fixtures
from fantrax.analytics.core.fantrax_scoring import get_rule, score_stat


def numeric(frame, field):
    return pd.to_numeric(frame.get(field, pd.Series(float("nan"), index=frame.index)), errors="coerce")


def ghost_tier(row):
    value = finite(row.get("ghost_points"))
    source = str(row.get("ghost_points_source", "MISSING"))
    if value is None: return "unavailable"
    if source in {"FANTRAX_COMPONENT_DERIVED", "VALIDATED_COMPONENT_DERIVED"}:
        coverage = finite(row.get("ghost_component_coverage", row.get("ghost_return_completeness")))
        return "validated_component" if coverage == 1 else "unverified"
    if source == "DERIVED_FROM_RETURNS_EXACT_ASSIST":
        if (str(row.get("assist_semantics")) == "FANTRAX_FANTASY_ASSIST"
                and str(row.get("clean_sheet_source", "")).startswith("FANTRAX")
                and finite(row.get("ghost_return_completeness")) == 1):
            return "complete_fantrax_returns"
        return "estimated"
    if source.startswith("DERIVED_FROM_RETURNS") or source == "ESTIMATED": return "estimated"
    if source in {"FROZEN_HISTORICAL", "FANTRAX_HISTORICAL"}: return "frozen_historical"
    return "unverified"


EXACT_GHOST = {"validated_component", "complete_fantrax_returns"}
ACCEPTED_GHOST = EXACT_GHOST | {"estimated", "frozen_historical"}


def make_result(metric, season, scope, values, expected, *, denominator=None, unit="observations",
                multiplier=1, sources=(), exactness="exact", authority="observed",
                qualified="", allow_partial_rate=False, attribution="proven", minimum=1):
    values = [finite(x) for x in values]
    valid = [x for x in values if x is not None]
    subtotal = sum(valid) if valid else None
    complete = len(valid) == expected and expected > 0
    den = finite(denominator)
    status = "complete" if complete else "partial" if valid else "unavailable"
    reason = qualified
    if not complete:
        reason = "; ".join(x for x in (reason, f"{len(valid)}/{expected} required observations usable") if x)
    value = subtotal if complete else None
    if denominator is not None:
        value = subtotal * multiplier / den if subtotal is not None and den is not None and den > 0 and (complete or allow_partial_rate) else None
        if den is None or den <= 0:
            status = "unavailable"
            reason = "; ".join(x for x in (reason, "No positive compatible denominator") if x)
    if qualified and status == "complete": status = "qualified"
    source_list=list(sources)
    if not valid:source_list=[]
    elif len(source_list)==len(values):source_list=[source for source,value in zip(source_list,values) if value is not None]
    elif len(source_list)==1:source_list*=len(valid)
    counts = tuple(sorted(Counter(str(x) for x in source_list).items()))
    return MetricResult(metric, str(season), scope, value, subtotal, den, unit, expected, len(valid),
        ", ".join(x[0] for x in counts) or "not_observed", authority, exactness, status,
        attribution, "displayable" if value is not None and len(valid) >= minimum else "insufficient_sample",
        reason, subtotal, counts)


def _flag(row, field):
    value = row.get(field)
    return None if pd.isna(value) else truth(value)


def minute_tier(sources):
    if any("DERIVED" in s or "ESTIMATED" in s for s in sources):return "estimated"
    if sources and all("FANTRAX" in s or "EXACT" in s or "VALIDATED" in s for s in sources):return "exact"
    return "unverified"


def evaluate_player(observations, player_periods, scope, fixtures, *, eligibility=None,
                    eligible_periods=None, allow_estimated_ghost=True):
    """Return shared fantasy/participation results for ONE player, no peer calculations.

    Period aggregates are usable only for whole-period queries. Match/window subsets
    require actual match attribution; mixed start/sub DGWs never borrow period FPts.
    """
    if observations.duplicated(["canonical_match_id"]).any():
        raise ValueError("Duplicate player-match observations")
    if not player_periods.empty and player_periods.period.duplicated().any():
        raise ValueError("Duplicate player-period observations")
    # Reconciled products retain hundreds of audit columns. Only compact facts
    # participate in scalar evaluation, avoiding repeated wide-frame copies.
    needed={"canonical_match_id","canonical_player_id","fantrax_player_id","fantrax_period","date","club_id",
        "appeared","started","fantrax_points","minutes","minutes_source","ghost_points","ghost_points_source",
        "ghost_component_coverage","ghost_return_completeness","assist_semantics","clean_sheet_source","attribution_status"}
    observations=observations[[c for c in observations if c in needed]]
    period_fields={"period","fantasy_points","appearance","start","minutes","minutes_source","ghost_points",
        "ghost_points_source","ghost_component_coverage","ghost_return_completeness","assist_semantics","clean_sheet_source"}
    player_periods=player_periods[[c for c in player_periods if c in period_fields]]
    obs = observations[observations.canonical_match_id.isin(scope.match_ids)].copy()
    weekly = player_periods[player_periods.period.isin(scope.periods)].copy()
    if eligible_periods is not None:
        obs=obs[obs.fantrax_period.isin(eligible_periods)]
        weekly=weekly[weekly.period.isin(eligible_periods)]
    apps = obs[obs.get("appeared", pd.Series(pd.NA, index=obs.index)).map(truth)
               | obs.get("started", pd.Series(pd.NA, index=obs.index)).map(truth)].copy()
    starts = apps[apps.get("started", pd.Series(pd.NA, index=apps.index)).map(truth)]
    unknown_starts = apps.get("started", pd.Series(pd.NA, index=apps.index)).isna().any()
    full_periods = scope.spec.kind in {"season", "last_gws", "gw"}
    group_map = {int(p): g for p, g in apps.dropna(subset=["fantrax_period"]).groupby("fantrax_period")}
    week_map = {int(r["period"]): r for r in weekly.to_dict("records")}
    periods = tuple(p for p in scope.periods if eligible_periods is None or p in eligible_periods)
    buckets = []
    for period in periods:
        group = group_map.get(period, apps.iloc[:0])
        w = week_map.get(period, {})
        records = group.to_dict("records")
        n = len(records)
        ns = sum(truth(r.get("started")) for r in records)
        # Period counts can identify aggregates but never invent match values.
        wa, ws = finite(w.get("appearance")), finite(w.get("start"))
        count_complete = wa is not None and wa == n
        start_complete = count_complete and ws is not None and ws == ns
        count_conflict=full_periods and wa is not None and wa!=n
        start_conflict=full_periods and ws is not None and ws!=ns
        match_points = [finite(r.get("fantrax_points")) for r in records]
        period_points = finite(w.get("fantasy_points")) if full_periods else None
        total = period_points if period_points is not None else (sum(match_points) if n and all(x is not None for x in match_points) else None)
        if n == 0 and wa == 0 and period_points is not None:
            total = period_points
        starter_points = [finite(r.get("fantrax_points")) for r in records if truth(r.get("started"))]
        start_total = sum(starter_points) if ns and all(x is not None for x in starter_points) else None
        if full_periods and ns > 0 and start_complete and ns == n and period_points is not None:
            start_total = period_points
        minute_values = [finite(r.get("minutes")) for r in records]
        minutes = sum(minute_values) if n and all(x is not None for x in minute_values) else None
        period_minutes = finite(w.get("minutes"))
        if full_periods and count_complete and period_minutes is not None:
            minutes = period_minutes
        if count_conflict and period_points is not None:minutes=None
        ghosts = []
        tiers = []
        start_ghosts = []
        for r in records:
            tier = ghost_tier(r)
            accepted = tier in ACCEPTED_GHOST and (allow_estimated_ghost or tier in EXACT_GHOST)
            ghosts.append(finite(r.get("ghost_points")) if accepted else None)
            tiers.append(tier)
            if truth(r.get("started")): start_ghosts.append(ghosts[-1])
        ghost = sum(ghosts) if n and all(x is not None for x in ghosts) else None
        sg = sum(start_ghosts) if ns and all(x is not None for x in start_ghosts) else None
        # Explicitly sourced period Ghost is permitted in all-start buckets only.
        wg = finite(w.get("ghost_points"))
        wt = ghost_tier(w)
        if full_periods and count_complete and wg is not None and wt in ACCEPTED_GHOST and (allow_estimated_ghost or wt in EXACT_GHOST):
            ghost = wg
            tiers = [wt] * n
            if start_complete and ns == n and ns > 0: sg = wg
        buckets.append(dict(period=period, n=n, ns=ns, total=total, start_total=start_total,
            minutes=minutes, ghost=ghost, start_ghost=sg, tiers=tiers,
            count_complete=count_complete, start_complete=start_complete,
            known_nonappearance=wa == 0, ghost_values=ghosts,count_conflict=count_conflict,start_conflict=start_conflict))
    result = {}
    season, sid = scope.season, scope.scope_id

    def put(name, values, expected, **kwargs):
        result[name] = make_result(name, season, sid, values, expected, **kwargs)
        return result[name]

    expected_periods = len(periods)
    period_values = [b["total"] for b in buckets]
    put("fantasy_points", period_values, expected_periods, unit="periods", sources=["Fantrax"] * len(buckets), authority="official_fantrax")
    # Counts are facts over proven observations, not inferred DNPs.
    count_reason = "Unknown starting status in appearance sample" if unknown_starts else ""
    for name, value in (("appearances", len(apps)), ("starts", len(starts)),
                        ("substitute_appearances", sum(_flag(r, "started") is False for r in apps.to_dict("records")))):
        verified_zero=eligible_periods is not None and full_periods and bool(periods) and all(b["known_nonappearance"] and b["start_complete"] for b in buckets)
        known = verified_zero or (len(obs) > 0 and (obs.get("appeared",pd.Series(pd.NA,index=obs.index)).notna()|obs.get("started",pd.Series(pd.NA,index=obs.index)).map(truth)).all())
        if name in {"starts","substitute_appearances"} and (unknown_starts or any(b["start_conflict"] for b in buckets)):known=False
        if any(b["count_conflict"] for b in buckets):known=False
        put(name, [value] if known else [], 1, unit="count", sources=["canonical_participation"],
            qualified=count_reason if name != "appearances" else "")
    start_buckets = [b for b in buckets if b["ns"] > 0]
    missing_starts=any(b["start_conflict"] for b in buckets)
    put("fantasy_points_per_start", [b["start_total"] for b in start_buckets], len(start_buckets)+int(missing_starts),
        denominator=len(starts), unit="starts", sources=["Fantrax"], authority="official_fantrax", qualified=count_reason)
    # Missing FPts in a bucket with no known appearances is still not appearance production.
    app_buckets = [b for b in buckets if b["n"] > 0]
    missing_appearances=any(b["count_conflict"] for b in buckets)
    put("fantasy_points_per_appearance", [b["total"] for b in app_buckets], len(app_buckets)+int(missing_appearances),
        denominator=len(apps), unit="appearances", sources=["Fantrax"], authority="official_fantrax")
    put("fantasy_points_per_gw", period_values, expected_periods, denominator=expected_periods, unit="eligible_periods",
        sources=["Fantrax"], authority="official_fantrax",
        qualified="Eligibility intervals unavailable; denominator is selected recorded/expected periods" if eligible_periods is None else "")
    minutes_sources = apps.get("minutes_source", pd.Series("UNVERIFIED_MINUTES", index=apps.index)).fillna("UNVERIFIED_MINUTES").astype(str).tolist()
    minute_quality = minute_tier(minutes_sources)
    tiers = [t for b in app_buckets for t in b["tiers"]]
    ghost_quality = "exact" if tiers and all(t in EXACT_GHOST for t in tiers) else "estimated" if any(t == "estimated" for t in tiers) else "frozen_historical" if tiers and all(t == "frozen_historical" for t in tiers) else "unverified"
    ghost_sources = tuple(apps.get("ghost_points_source", pd.Series("MISSING", index=apps.index)).fillna("MISSING").astype(str))
    start_ghost_sources=tuple(starts.get("ghost_points_source",pd.Series("MISSING",index=starts.index)).fillna("MISSING").astype(str))
    put("ghost_points", [b["ghost"] for b in app_buckets], len(app_buckets), unit="appearances",
        sources=ghost_sources, exactness=ghost_quality, authority="ghost_derivation")
    put("ghost_points_per_start", [b["start_ghost"] for b in start_buckets], len(start_buckets)+int(missing_starts),
        denominator=len(starts), unit="starts", sources=start_ghost_sources,
        exactness="exact" if all(ghost_tier(r) in EXACT_GHOST for r in starts.to_dict("records")) else ghost_quality,
        authority="ghost_derivation", qualified=count_reason)
    put("ghost_points_per_appearance", [b["ghost"] for b in app_buckets], len(app_buckets),
        denominator=len(apps), unit="appearances", sources=ghost_sources,
        exactness=ghost_quality, authority="ghost_derivation")
    put("minutes", [b["minutes"] for b in app_buckets], len(app_buckets), unit="minutes", sources=minutes_sources, exactness=minute_quality)
    if len(obs)>0 and len(apps)==0 and periods and all(b["known_nonappearance"] for b in buckets):
        result["minutes"]=make_result("minutes",season,sid,[0.],1,unit="proven_nonappearance_window",sources=["canonical participation + official period counts"],authority="proven_nonappearance")
    start_minutes = numeric(starts, "minutes").tolist()
    start_minute_sources=starts.get("minutes_source",pd.Series("UNVERIFIED",index=starts.index)).fillna("UNVERIFIED").astype(str).tolist()
    put("minutes_per_start", start_minutes, len(starts)+int(missing_starts), denominator=len(starts), unit="starts", sources=start_minute_sources, exactness=minute_tier(start_minute_sources))
    # Explicit appearance AND explicit nonstart are required. Never allocate
    # residual official period minutes to a substitute in a DGW.
    subs=obs[obs.get("appeared",pd.Series(pd.NA,index=obs.index)).map(truth)
        &obs.get("started",pd.Series(pd.NA,index=obs.index)).map(lambda value:not pd.isna(value) and _flag({"v":value},"v") is False)]
    sub_minutes=numeric(subs,"minutes").where(numeric(subs,"minutes").ge(0)).tolist()
    sub_sources=subs.get("minutes_source",pd.Series("UNVERIFIED",index=subs.index)).fillna("UNVERIFIED").astype(str).tolist()
    unresolved_subs=unknown_starts or missing_appearances or missing_starts or obs.get("appeared",pd.Series(pd.NA,index=obs.index)).isna().any() or (obs.empty and not(periods and all(b["known_nonappearance"] for b in buckets)))
    sub_result=put("minutes_per_substitute_appearance",sub_minutes,len(subs),denominator=len(subs),unit="substitute_appearances",
        sources=sub_sources,exactness=minute_tier(sub_sources),qualified="Substitute denominator unresolved" if unresolved_subs else "")
    if unresolved_subs:
        result["minutes_per_substitute_appearance"]=replace(sub_result,value=None,status="unavailable",denominator=None)
    elif len(subs)==0:
        result["minutes_per_substitute_appearance"]=replace(sub_result,status="not_applicable",reason="No proven substitute appearances",exactness="exact")
    for field, output in (("total", "fantasy_points_per_90"), ("ghost", "ghost_points_per_90")):
        # Pair numerator and minutes at identical aggregate grain.
        usable = [b for b in app_buckets if b[field] is not None and b["minutes"] is not None]
        values = [b[field] for b in usable]
        denominator = sum(b["minutes"] for b in usable)
        put(output, values, len(app_buckets)+int(missing_appearances), denominator=denominator, multiplier=90, unit="minutes",
            sources=ghost_sources if field == "ghost" else ("Fantrax",),
            exactness="estimated" if "estimated" in {minute_quality, ghost_quality if field == "ghost" else "exact"} else "frozen_historical" if field=="ghost" and ghost_quality=="frozen_historical" else minute_quality,
            authority="ghost_derivation" if field=="ghost" else "official_fantrax")
    put("starts_among_appearances", [len(starts)] if len(apps) else [], 1,
        denominator=len(apps), multiplier=100, unit="appearances", sources=["canonical_participation"], qualified=count_reason)
    team_scope=fixtures[fixtures.match_id.isin(scope.match_ids)] if "match_id" in fixtures else fixtures
    team, membership = eligible_team_fixtures(team_scope, observations, eligibility)
    opportunities = len(team)
    known_matches = obs.canonical_match_id.nunique()
    period_participation=eligible_periods is not None and full_periods and bool(periods) and all(b["count_complete"] and b["start_complete"] for b in buckets)
    verified_opportunities=membership == "verified_intervals" and result["starts"].value is not None and (known_matches == opportunities or period_participation)
    qualifier = "" if verified_opportunities else "Membership or nonappearance evidence incomplete; observed opportunity envelope only"
    put("starts_per_team_match", [result["starts"].value] if result["starts"].value is not None and (known_matches or period_participation) else [], 1, denominator=opportunities,
        multiplier=100, unit="eligible_team_matches", sources=["canonical_participation"], qualified=qualifier)
    put("minutes_per_team_match", [result["minutes"].value] if result["minutes"].value is not None else [], 1,
        denominator=opportunities, unit="eligible_team_matches", sources=minutes_sources, exactness=minute_quality, qualified=qualifier)
    scores = numeric(starts, "fantrax_points")
    complete_scores = len(scores) > 0 and scores.notna().all()
    for name, minimum, calculate in (
        ("median_fantasy_points_per_start", 3, lambda s: s.median()),
        ("floor_p10", 10, lambda s: s.quantile(.1, interpolation="linear")),
        ("ceiling_p90", 10, lambda s: s.quantile(.9, interpolation="linear")),
        ("start_score_stddev", 2, lambda s: s.std(ddof=0))):
        valid = complete_scores and len(scores) >= minimum
        evidence=make_result(name,season,sid,scores.tolist(),len(scores),unit="individual_scored_starts",sources=["Fantrax"]*int(scores.notna().sum()))
        result[name]=replace(evidence,value=float(calculate(scores)) if valid else None,numerator=None,denominator=None,
            status="complete" if valid else "unavailable",observed_subtotal=None,
            sample_eligibility="displayable" if valid else "insufficient_sample",
            reason="" if valid else f"Requires {minimum} individual scored starts and complete start-score coverage")
    fp, gp = result["fantasy_points"], result["ghost_points"]
    dependency_ok = fp.value is not None and fp.value > 0 and gp.value is not None and ghost_quality == "exact" and all(b["n"] or b["known_nonappearance"] for b in buckets)
    put("return_dependency", [fp.value - gp.value] if dependency_ok else [], 1,
        denominator=fp.value if dependency_ok else 0, multiplier=100, unit="fantasy_points", sources=ghost_sources,
        qualified="" if dependency_ok else "Requires complete exact Ghost and positive FPts over identical observations")
    return result


def observation_metrics(matches, fields, *, season, scope_id, bases=("Total","Per Start","Per 90"),provider=None):
    """Vectorized count/total/rate preparation shared by scalar and table adapters."""
    prefix=provider.lower()+"_" if provider else ""
    relevant={"appeared","started","rating","minutes_source",prefix+"minutes","xg_provider","xa_provider"}
    relevant.update(prefix+field for field in fields)
    relevant.update(field+suffix for field in fields for suffix in ("_source","_provider"))
    if "xgi" in fields:relevant.update({prefix+"xg",prefix+"xa"})
    frame=matches[[c for c in matches if c in relevant]]
    if "appeared" in frame:frame=frame[frame.appeared.map(truth)]
    elif "rating" in frame:frame=frame[numeric(frame,"rating").notna()|frame.get("started",pd.Series(False,index=frame.index)).map(truth)]
    size=len(frame)
    minutes=numeric(frame,prefix+"minutes").to_numpy(dtype=float,na_value=np.nan)
    starts=frame.get("started",pd.Series(False,index=frame.index)).map(truth).to_numpy(dtype=bool)
    minute_sources=frame.get("minutes_source",pd.Series("PROVIDER" if provider else "UNVERIFIED",index=frame.index)).fillna("UNVERIFIED").astype(str).to_numpy()
    prepared={}
    for field in fields:
        if field=="xgi":
            values=(numeric(frame,prefix+"xg")+numeric(frame,prefix+"xa")).to_numpy(dtype=float,na_value=np.nan)
            if provider is None:
                a=frame.get("xg_provider",pd.Series(pd.NA,index=frame.index));b=frame.get("xa_provider",pd.Series(pd.NA,index=frame.index))
                valid=(a.notna()&a.eq(b)&~a.isin(["MISSING","MIXED_METRICS"])).fillna(False).to_numpy(dtype=bool)
                values=np.where(valid,values,np.nan)
        else:values=numeric(frame,prefix+field).to_numpy(dtype=float,na_value=np.nan)
        sources=([provider]*size if provider else frame.get(field+"_provider",frame.get(field+"_source",pd.Series("source-specific observation",index=frame.index))).fillna("MISSING").astype(str).tolist())
        for basis in bases:
            selected=starts if basis=="Per Start" else np.ones(size,dtype=bool)
            expected=int(selected.sum())
            den=None;unit="observations";mult=1;quality="exact"
            if basis=="Per 90":
                mask=selected&np.isfinite(values)&np.isfinite(minutes)&(minutes>=0)
                chosen=values[mask].tolist();den=float(minutes[mask].sum());unit="compatible_minutes";mult=90
                used_sources=minute_sources[mask]
                quality="estimated" if any("DERIVED" in s or "ESTIMATED" in s for s in used_sources) else "exact" if provider or (len(used_sources)>0 and all("FANTRAX" in s or "EXACT" in s or "VALIDATED" in s for s in used_sources)) else "unverified"
            else:
                mask=selected
                chosen=values[selected].tolist()
                if basis in {"Per Start","Per Appearance"}:den=expected;unit="starts" if basis=="Per Start" else "appearances"
            names=[sources[i] for i in range(size) if mask[i] and math.isfinite(values[i])]
            identifier=field if basis in {"Total","Natural"} else field+({"Per 90":"_per_90","Per Appearance":"_per_appearance"}.get(basis,"_per_start"))
            prepared[(field,basis)]=make_result(identifier,season,scope_id,chosen,expected,denominator=den,unit=unit,
                multiplier=mult,sources=names,exactness=quality,allow_partial_rate=basis=="Per 90")
    return prepared


def observation_metric(matches, field, *, season, scope_id, basis="Total", provider=None):
    """Typed advanced metrics on compatible row sets; partial totals stay subtotals."""
    from analytics.players.metric_contracts import FIXED_METRICS
    if matches.empty:
        return make_result(field, season, scope_id, [], 0, sources=[provider or "not_observed"],
            denominator=0 if basis != "Total" or field in FIXED_METRICS else None)
    pairs = {"xg_per_shot": ("xg", "shots", 1), "sot_rate": ("shots_on_target", "shots", 100),
        "pass_completion_pct": ("passes_completed", "passes_attempted", 100),
        "cross_success_pct": ("accurate_crosses", "cross_attempts", 100),
        "dribble_success_pct": ("successful_dribbles", "dribbles_attempted", 100),
        "aerial_win_pct": ("aerial_wins", "aerial_attempts", 100)}
    if field not in pairs and field not in FIXED_METRICS:
        return observation_metrics(matches,(field,),season=season,scope_id=scope_id,bases=(basis,),provider=provider)[(field,basis)]
    prefix = provider.lower() + "_" if provider else ""
    needed={"appeared","started","rating",prefix+field,prefix+"minutes",field+"_source","minutes_source",field+"_provider"}
    if field in pairs:
        a,b,_=pairs[field];needed.update({prefix+a,prefix+b,a+"_provider",b+"_provider"})
    if field=="xgi":needed.update({prefix+"xg",prefix+"xa","xg_provider","xa_provider"})
    frame = matches[[c for c in matches if c in needed]].copy()
    if "appeared" in frame: frame = frame[frame.appeared.map(truth)]
    elif "rating" in frame: frame = frame[numeric(frame, "rating").notna() | frame.get("started", pd.Series(False, index=frame.index)).map(truth)]
    if basis == "Per Start" and field not in FIXED_METRICS:
        frame = frame[frame.get("started", pd.Series(False, index=frame.index)).map(truth)]
    source = provider or "source-specific observation"
    source_values=frame.get(field+"_provider",frame.get(field+"_source",pd.Series(source,index=frame.index))).fillna("MISSING").astype(str)
    if provider:source_values=pd.Series(provider,index=frame.index)
    if field in pairs:
        a, b, mult = pairs[field]
        numerator, denominator = numeric(frame, prefix + a), numeric(frame, prefix + b)
        mask = numerator.notna() & denominator.notna()
        if field=="xg_per_shot" and provider is None and "xg_provider" in frame and "shots_provider" in frame:
            mask &= frame.xg_provider.eq(frame.shots_provider)&frame.xg_provider.notna()
        result = make_result(field, season, scope_id, numerator[mask].tolist(), len(frame),
            denominator=denominator[mask].sum(), multiplier=mult, unit=b, sources=source_values[mask].tolist(),
            allow_partial_rate=True)
        return result
    values = numeric(frame, prefix + field)
    if field == "xgi":
        xg, xa = numeric(frame, prefix + "xg"), numeric(frame, prefix + "xa")
        values = xg + xa
        if not provider:
            xgp = frame.get("xg_provider", pd.Series(pd.NA, index=frame.index))
            xap = frame.get("xa_provider", pd.Series(pd.NA, index=frame.index))
            values = values.where(xgp.notna() & xgp.eq(xap) & ~xgp.isin(["MISSING", "MIXED_METRICS"]))
    if field in {"rating", "set_piece_rank"}:
        if field == "set_piece_rank":
            unique = values.dropna().unique()
            return make_result(field, season, scope_id, unique.tolist() if len(unique) == 1 else [], 1, sources=[source])
        return make_result(field, season, scope_id, values.tolist(), len(frame), denominator=values.count(), unit="rated_observations", sources=[source], allow_partial_rate=True)
    if basis == "Per 90":
        minutes = numeric(frame, prefix + "minutes")
        mask = values.notna() & minutes.notna() & minutes.ge(0)
        minute_sources=frame.get("minutes_source",pd.Series("PROVIDER" if provider else "UNVERIFIED",index=frame.index)).fillna("UNVERIFIED").astype(str)
        exactness="estimated" if minute_sources[mask].str.contains("DERIVED|ESTIMATED").any() else "exact" if provider or minute_sources[mask].str.contains("FANTRAX|EXACT|VALIDATED").all() else "unverified"
        return make_result(field+"_per_90", season, scope_id, values[mask].tolist(), len(frame), denominator=minutes[mask].sum(),
            multiplier=90, unit="compatible_minutes", sources=source_values[mask].tolist(), allow_partial_rate=True,exactness=exactness)
    return make_result(field if basis=="Total" else field+"_per_start", season, scope_id, values.tolist(), len(frame),
        denominator=len(frame) if basis == "Per Start" else None,
        unit="starts" if basis == "Per Start" else "observations", sources=source_values[values.notna()].tolist())


def score_components(units, season, scope_id, components, *, position=None):
    """Score unique native match units then sum. Historical rules never fall back."""
    if not units.empty and ("canonical_match_id" not in units or units.canonical_match_id.duplicated().any()):
        raise ValueError("Unique native scoring units required")
    results = {}
    for code, field in components:
        values, sources, qualities = [], [], []
        for row in units.to_dict("records"):
            count = finite(row.get(field))
            pos = row.get("started_position")
            if pd.isna(pos): pos = row.get("ghost_scoring_position")
            if pd.isna(pos): pos = position
            native = row.get("attribution_status", "EXACT_SINGLE_FIXTURE_PERIOD") == "EXACT_SINGLE_FIXTURE_PERIOD"
            try:
                value = score_stat(str(season), pos, code, count) if native and count is not None else None
            except (KeyError, ValueError): value = None
            values.append(value)
            sources.append(str(row.get(field + "_source", "unverified_component")))
            qualities.append("exact" if str(row.get(field + "_source", "")).startswith("FANTRAX") and pd.notna(row.get("started_position")) else "estimated")
        results[code] = make_result(field + "_fantasy_contribution", season, scope_id, values, len(units),
            sources=sources, exactness="exact" if qualities and all(x == "exact" for x in qualities) else "estimated",
            authority="season_scoring_configuration", attribution="native_match_units",
            qualified="" if any(x is not None for x in values) else "Missing season rules, scoring position, components, or native attribution")
    return results


def rate_from_period_observations(frame, basis, *, season="unknown",scope_id="period-observations"):
    """Compatibility adapter for proven aggregate player-period rows, including DGWs."""
    points=numeric(frame,"fantasy_points")
    apps=numeric(frame,"appearance")
    starts=numeric(frame,"start")
    if basis=="Per Start":
        selected=starts.gt(0)
        values=points[selected].where(apps[selected].eq(starts[selected]))
        denominator=starts[selected].sum()
        return make_result("fantasy_points_per_start",season,scope_id,values.tolist(),int(selected.sum()),denominator=denominator,unit="starts",sources=["Fantrax"],attribution="all-start-period-buckets")
    if basis=="Per Game":
        unknown=apps.isna().any()
        selected=apps.gt(0)
        return make_result("fantasy_points_per_appearance",season,scope_id,points[selected].tolist(),int(selected.sum())+(1 if unknown else 0),denominator=apps[selected].sum(),unit="appearances",sources=["Fantrax"])
    minutes=numeric(frame,"minutes")
    selected=apps.gt(0)|starts.gt(0)|points.fillna(0).ne(0)
    mask=selected&points.notna()&minutes.notna()
    return make_result("fantasy_points_per_90",season,scope_id,points[mask].tolist(),int(selected.sum()),denominator=minutes[mask].sum(),multiplier=90,unit="minutes",sources=["Fantrax"])
