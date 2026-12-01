"""Overview presentation records built from existing comparison evidence."""
from copy import deepcopy
from analytics.players.research_comparison import ComparisonMetric as Metric,cross_season_comparison
from analytics.players.research_overview import FANTASY_AXES,ATTACKING_AXES,DEFENSIVE_AXES


KPI_METRICS=(Metric("fantasy_points","Per Start"),Metric("ghost_points","Per Start"),Metric("fantasy_points","Per GW"),
    Metric("starts","Natural"),Metric("xgi","Per 90"),Metric("minutes_per_start","Natural"),
    Metric("minutes_per_substitute_appearance","Natural"),Metric("starts_per_team_match","Natural"),
    Metric("appearances","Natural"),Metric("substitute_appearances","Natural"))


def strict_compatibility(current,historical):
    if current is None or historical is None:return {"compatible":False,"reasons":("Historical/current identity or observation unavailable",)}
    result=cross_season_comparison([current],[historical])[0]
    reasons=list(result["reasons"])
    a,b=current.get("metric_result"),historical.get("metric_result")
    if a and b:
        if a["denominator_unit"]!=b["denominator_unit"]:reasons.append("Different denominator semantics")
        if a["methodology_version"]!=b["methodology_version"]:reasons.append("Different calculation methodology versions")
    else:reasons.append("Required metric evidence unavailable")
    if not result["raw_comparable"] and not reasons:reasons.append("Required metric value unavailable")
    return {"compatible":not reasons,"reasons":tuple(dict.fromkeys(reasons))}


def kpi_records(context,player_id):
    position=context.selected_service(KPI_METRICS).inspect(str(player_id))
    overall=context.selected_service(KPI_METRICS,cohort_kind="league").inspect(str(player_id))
    by={(r["metric"],r["rate_basis"]):r for r in position}
    league={(r["metric"],r["rate_basis"]):r for r in overall}
    output=[]
    for metric in KPI_METRICS[:6]:
        row=by[(metric.field,metric.basis)];all_row=league[(metric.field,metric.basis)]
        r=row["metric_result"] or {}
        authority="verified" if r.get("status")=="complete" else "qualified" if r.get("denominator") is not None else "unavailable"
        record={"metric_id":metric.field,"rate_basis":metric.basis,"season":context.service.population.query.season,
            "scope_id":context.service.population.scope_id,"scope_label":context.service.population.scope_label,
            "value":row["value"],"numerator":r.get("numerator"),"denominator":r.get("denominator"),
            "denominator_unit":r.get("denominator_unit"),"denominator_authority":authority,
            "quality":r.get("exactness"),"status":r.get("status"),"source":r.get("source"),"provider":row["provider"],
            "coverage":{"observed":r.get("observed_observations"),"expected":r.get("expected_observations")},
            "sample":row["sample"],"metric_result":r,"publication_eligible":row["sample_eligible"],
            "position":{"position":row["comparison_position"],"rank":row["competition_rank"],"percentile":row["percentile"],"cohort_size":row["eligible_peer_count"],"suppression_reasons":row["suppression_reasons"]},
            "overall":{"rank":all_row["competition_rank"],"percentile":all_row["percentile"],"cohort_size":all_row["eligible_peer_count"],"suppression_reasons":all_row["suppression_reasons"]},
            "suppression_reasons":row["suppression_reasons"],"secondary":None}
        if metric.field=="minutes_per_start":
            sub=by[("minutes_per_substitute_appearance","Natural")]
            record["secondary"]={"metric_id":"minutes_per_substitute_appearance","value":sub["value"],
                "display_status":"N/A" if sub["metric_result"] and sub["metric_result"]["status"]=="not_applicable" else "unavailable" if sub["value"] is None else "available",
                "metric_result":sub["metric_result"],"suppression_reasons":sub["suppression_reasons"]}
        if metric.field=="starts":
            rate=by[("starts_per_team_match","Natural")];rr=rate["metric_result"] or {}
            verified=rr.get("status")=="complete" and rr.get("exactness")!="unverified"
            record["denominator"]=rr.get("denominator") if verified else None
            record["denominator_unit"]="eligible_team_matches"
            record["denominator_authority"]="verified" if verified else "qualified" if rr.get("denominator") is not None else "unavailable"
            record["secondary"]={"start_rate":rate["value"] if verified else None,"eligible_team_matches":record["denominator"],
                "metric_id":"starts_per_team_match","publication_eligible":rate["sample_eligible"] if verified else False,
                "denominator_authority":record["denominator_authority"],"suppression_reasons":rate["suppression_reasons"],
                "observed_appearances":by[("appearances","Natural")]["value"],"proven_substitutes":by[("substitute_appearances","Natural")]["value"],
                "qualified_observed_value":rate["value"] if not verified else None,"qualified_observed_denominator":rr.get("denominator") if not verified else None,
                "metric_result":rr,"reason":rr.get("reason","")}
        output.append(record)
    return output


def radar_records(context,player_id,mode="Position"):
    if mode not in {"Position","League","Last Season"}:raise ValueError("Unknown Overview comparison mode")
    from core.services.player_research_ui import FIELD_MAP
    charts=[]
    for name,axes in (("Fantasy",FANTASY_AXES),("Attacking",ATTACKING_AXES),("Defensive",DEFENSIVE_AXES)):
        metrics=tuple(FIELD_MAP[field] for label,field,old in axes)
        current=context.selected_service(metrics,cohort_kind="league" if mode=="League" else "position").inspect(str(player_id))
        historic=[];historical_id=None
        if mode=="Last Season":
            historical_id=context.historical_id(str(player_id))
            service=context.selected_service(metrics,historical=True)
            if historical_id in service.identities:historic=service.inspect(historical_id)
        now={(r["metric"],r["rate_basis"]):r for r in current};old={(r["metric"],r["rate_basis"]):r for r in historic}
        values=[]
        for (label,field,oldfield),metric in zip(axes,metrics):
            a=now[(metric.field,metric.basis)];b=old.get((metric.field,metric.basis))
            compatible=strict_compatibility(a,b) if mode=="Last Season" else {"compatible":True,"reasons":()}
            common=compatible["compatible"] and a["percentile"] is not None and b is not None and b["percentile"] is not None
            if mode=="Last Season" and compatible["compatible"] and not common:
                compatible={"compatible":True,"reasons":("Both seasons require qualified percentiles",)}
            values.append({"axis": "Window Points" if label=="Season Points" and context.window!="Season" else label,
                "metric_id":metric.field,"rate_basis":metric.basis,"current_value":a["value"],"current_percentile":a["percentile"],
                "current":a,"historical_value":b["value"] if b else None,"historical_percentile":b["percentile"] if common else None,
                "historical":b,"compatibility":compatible,"common_qualified":common})
        count=sum(axis["common_qualified"] for axis in values)
        eligible=mode=="Last Season" and count>=3
        overlay=None
        if eligible:
            overlay={"current":[axis["current_percentile"] if axis["common_qualified"] else None for axis in values],
                "historical":[axis["historical_percentile"] if axis["common_qualified"] else None for axis in values]}
        charts.append({"chart":name,"mode":mode,"axes":values,"current_season":context.service.population.query.season,
            "current_scope":context.service.population.scope_label,"historical_season":"2526" if mode=="Last Season" else None,
            "historical_scope":"Frozen full season; separate qualified cohort" if mode=="Last Season" else None,
            "historical_player_id":historical_id,"overlay_eligible":eligible,"common_qualified_axes":count,"overlay":overlay,
            "overlay_reason":"" if eligible or mode!="Last Season" else "Fewer than three strictly compatible, commonly qualified axes"})
    return charts
