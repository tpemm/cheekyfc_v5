"""Display-only adapters for the authoritative Overview presentation records."""
from html import escape
import math
import json


def number(value, digits=2):
    return "—" if value is None or not math.isfinite(float(value)) else f"{value:,.{digits}f}"


CSS = """<style>
.overview-kpis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:12px 0}
.overview-card,.overview-tile{background:var(--ft-card-background,#fff);border:1px solid var(--ft-border,#d9e0e8);border-radius:12px;padding:12px 16px;min-width:0}
.overview-label{font-size:.8rem;color:var(--ft-text-secondary,#526171)}.overview-value{font-size:1.85rem;font-weight:700;line-height:1.3}
.overview-detail{font-size:.78rem;margin-top:4px;overflow-wrap:anywhere}.overview-periods{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px;margin:8px 0 14px}
.overview-tile{padding:10px;text-align:center}.overview-tile strong{display:block;font-size:1.2rem}
.overview-recent strong{font-size:1.65rem;font-weight:750;line-height:1.35;margin:3px 0}
.overview-favorable{background:color-mix(in srgb,var(--ft-positive,#287a5b) 18%,var(--ft-card-background,#fff));border-top:3px solid #287a5b}
.overview-neutral{background:color-mix(in srgb,var(--ft-warning,#a66a18) 19%,var(--ft-card-background,#fff));border-top:3px solid #a66a18}
.overview-difficult{background:color-mix(in srgb,var(--ft-negative,#b34d4a) 17%,var(--ft-card-background,#fff));border-top:3px solid #b34d4a}
.overview-unknown{background:color-mix(in srgb,var(--ft-missing-data,#8a96a3) 15%,var(--ft-card-background,#fff));border-top:3px solid #8a96a3}
.overview-match{padding:5px 2px;border-radius:6px}.overview-fallback{display:block;margin-top:4px;font-size:.75rem}
@media(max-width:900px){.overview-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.overview-periods{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:540px){.overview-kpis{grid-template-columns:minmax(0,1fr)}.overview-periods{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>"""


def suppression_label(record):
    """Translate actual service reasons; no display-layer eligibility decisions."""
    reasons='; '.join(record.get('suppression_reasons') or ()).lower()
    if 'selected position is not' in reasons:return 'Position not eligible'
    if 'proven starts' in reasons:return 'Insufficient starts'
    if 'eligible completed periods' in reasons:return 'Insufficient eligible periods'
    if 'estimated ghost excluded' in reasons:return 'Estimated Ghost'
    if 'complete relevant coverage' in reasons:return 'Coverage incomplete'
    if 'unverified authority' in reasons:return 'Source unverified'
    if 'peer' in reasons:return 'Insufficient peers'
    if 'compatible minutes' in reasons:return 'Insufficient minutes'
    if 'appearances' in reasons:return 'Insufficient appearances'
    return 'Qualification required'


def scope_period_label(periods):
    if not periods:return 'No periods'
    if len(periods)>1 and tuple(periods)==tuple(range(periods[0],periods[-1]+1)):
        return f'GW{periods[0]}–{periods[-1]}'
    return ', '.join(f'GW{p}' for p in periods)


def missing_axis_reason(axis):
    current=axis.get('current') or {};metric=current.get('metric_result') or {}
    reasons='; '.join(current.get('suppression_reasons') or ())
    if 'No default positive/negative interpretation' in reasons:return 'No directional percentile'
    if metric.get('status')=='partial':
        return f"Coverage incomplete · {metric.get('observed_observations')}/{metric.get('expected_observations')} observations"
    return suppression_label(current)


def cards_html(records,scoring=None):
    labels = ("FPts / Start", "Ghost / Start", "FPts / GW", "Starts", "xGI / 90", "Minutes / Start")
    cards = []
    for i, (label, record) in enumerate(zip(labels, records)):
        details = []
        for key, cohort in (("position", record["position"].get("position", "Position")), ("overall", "Overall")):
            rank = record[key].get("rank")
            if rank is not None:
                details.append(f"#{int(rank)} {cohort}")
        if i == 2 and record["denominator_authority"] != "verified":
            if record['value'] is not None:details=['Eligibility unverified · Unranked']
            elif scoring and scoring['pending_periods']:
                details=[', '.join(f'GW{p}' for p in scoring['pending_periods'])+' scoring pending']
            elif 'required observations usable' in (record.get('metric_result') or {}).get('reason',''):
                details=['Scoring data incomplete']
            else:details=[suppression_label(record)]
        elif i==2 and not details:
            details=['Unranked · '+suppression_label(record)]
        secondary = record.get("secondary") or {}
        if i == 3:
            if record["denominator_authority"] == "verified":
                details = [f"{number(secondary.get('start_rate'),0)}% Start Rate"]
            else:
                details = [f"{number(secondary.get('observed_appearances'),0)} appearances · {number(secondary.get('proven_substitutes'),0)} subs",
                           "Eligibility unverified"]
        if i == 4:
            coverage = record["coverage"]
            provider={'BZZOIRO':'Bzzoiro','UNDERSTAT':'Understat'}.get(record['provider'],record['provider'])
            details = [f"{provider} · {number(record['denominator'],0)} min · {coverage['observed']}/{coverage['expected']} apps covered"]
            if record['status'] not in {'complete','partial'}:details.append(str(record['status']).capitalize())
        if i == 5:
            value = secondary.get("display_status")
            shown = value if value in {"N/A", "unavailable"} else number(secondary.get("value"), 1)
            quality = (secondary.get("metric_result") or {}).get("exactness", "")
            sub_status=(secondary.get('metric_result') or {}).get('status')
            qualifier=' (est.)' if quality=='estimated' else ' (partial)' if sub_status=='partial' else ' (unverified)' if quality=='unverified' else ''
            details = [f"Minutes / Sub: {shown}"+qualifier]
        if i == 1:
            if record['quality'] and record['quality'] not in {'exact','frozen_historical'}:details.append(str(record['quality']).capitalize())
            if record['status']=='partial':details.append('Partial coverage')
            if record['quality']=='frozen_historical':details.append('Frozen historical')
        if i < 2 and not any(record[k].get("rank") is not None for k in ("position", "overall")):
            details.insert(0,'Unranked · '+suppression_label(record))
        native = record.get("native_participation")
        native_value = None
        if native is not None and i == 3:
            native_value = native["starts"]
            details = [f'{native["covered"]}/{native["requested"]} GWs verified',
                       f'{native["appearances"]} apps · {native["substitutes"]} subs']
        expected_display = record.get("expected_display")
        if i == 4 and (native is not None or expected_display is not None):
            expected = expected_display or record
            coverage = expected["coverage"]
            known = max(native["appearances"] if native else 0, coverage["expected"])
            details = [f"{provider} · {number(expected['denominator'],0)} min · "
                       f"{coverage['observed']}/{known} confirmed apps covered"]
            if native and native["covered"] < native["requested"]:
                details.append("Participation coverage incomplete")
            if expected["status"] not in {"complete", "partial"}:
                details.append(str(expected["status"]).capitalize())
            provisional = expected.get("provisional_periods", ())
            if provisional:
                details.append("Provisional Bzzoiro · " + ", ".join(f"GW{p}" for p in provisional))
        if native is not None and i == 5:
            start, sub = native["start_minutes"], native["sub_minutes"]
            native_value = start["value"]
            details = [f'{start["covered"]}/{start["confirmed"]} confirmed starts with attributable minutes',
                       f'{native["covered"]}/{native["requested"]} GWs verified',
                       f'Minutes / Sub: {number(sub["value"], 1)} ({sub["covered"]}/{sub["confirmed"]} confirmed subs)']
        tooltip = f"{record['scope_label']} · {record['source']} · numerator {record['numerator']} / denominator {record['denominator']} {record['denominator_unit']} · {record['denominator_authority']} · {record['quality']} · {record['status']}"
        tooltip += " · " + "; ".join(record.get("suppression_reasons") or ())
        tooltip += " · " + str((record.get("metric_result") or {}).get("reason", ""))
        tooltip += ' · '+json.dumps(dict(provider=record.get('provider'),coverage=record.get('coverage'),metric_result=record.get('metric_result'),secondary=secondary,overall_reasons=record['overall'].get('suppression_reasons',())),default=str)
        primary=number(record['value'],0 if i==3 else 1 if i==5 else 2)
        if i == 4 and expected_display is not None:
            primary = number(expected_display["value"])
            tooltip = "Bzzoiro paired player xG, xA and minutes · " + json.dumps(expected_display)
        if native is not None and i in {3, 5}:
            primary = number(native_value, 0 if i == 3 else 1)
            tooltip = native["source"] + " · " + json.dumps(native)
        if i==3 and native is None and record['denominator_authority']=='verified':primary+=' / '+number(record['denominator'],0)
        if i == 0:
            points = native["start_points"] if native else {}
            start_count = record["denominator"]
            if points.get("value") is not None and (record["value"] is None
                    or points["covered"] > (start_count or 0)):
                primary = number(points["value"])
                start_count = points["covered"]
                details = ["Unranked"]
                tooltip = "Official Fantrax points in whole player-periods with only verified starts"
            if primary != "—" and start_count is not None:
                details.insert(0, f"{int(start_count)} verified " + ("start" if start_count == 1 else "starts"))
        fallback=''
        if i==2 and record['value'] is None and scoring and scoring.get('complete_data_context'):
            context=scoring['complete_data_context']
            eligibility='Eligibility unverified' if context['eligibility_authority']!='verified' else 'Eligibility verified'
            scope=context['scope_label']+' · '+scope_period_label(context['periods'])
            fallback=f'<span class="overview-fallback" title="{escape(json.dumps(context,default=str),quote=True)}">{number(context["value"])} through GW{context["through_period"]} · {escape(eligibility)}<br>{escape(scope)} · Unranked</span>'
        if i == 4:
            for field, metric in record.get("display_components", {}).items():
                observed, expected = metric["coverage"]["observed"], metric["coverage"]["expected"]
                known = max(expected, native["appearances"] if native else 0)
                detail = (f'{field[0]}{field[1].upper()}/90 {number(metric["value"])} · '
                          f'{number(metric["denominator"], 0)} compatible min · {observed}/{known} apps')
                fallback += f'<span class="overview-fallback">{escape(detail)}</span>'
        cards.append(f'<div class="overview-card" title="{escape(tooltip,quote=True)}"><div class="overview-label">{label}</div><div class="overview-value">{primary}</div><div class="overview-detail">{escape(" · ".join(details))}{fallback}</div></div>')
    return '<div class="overview-kpis">'+"".join(cards)+"</div>"


def recent_html(records):
    tiles = []
    for r in records:
        score = number(r.get("score"), 1) if r.get("score") is not None else "—"
        status = "DNP" if r.get("appearance_status") == "confirmed_nonappearance" else str(r.get("status", "unknown")).replace("_", " ").capitalize()
        if r.get("status") in {"outside_eligibility", "blank"}:
            status = r["status"].replace("_", " ").capitalize()
        status = {"Confirmed appearance":"Played", "Unavailable acquisition":"Acquisition unknown"}.get(status,status)
        status={'Played':'','Appearance':'','Blank':'Blank GW'}.get(status,status)
        if r.get('score') is None and r.get('scoring_status')=='pending_acquisition' and r.get('status')!='outside_eligibility':
            status='Blank GW · Data pending' if r.get('status')=='blank' else 'Data pending'
        role = r.get("participation_role")
        if role and r.get("status") not in {"outside_eligibility", "blank"}:
            status = {"start": "Start", "substitute": "Sub", "mixed": "Starts and subs", "nonappearance": "DNP"}[role]
        opponents = " · ".join(f"{o.get('opponent_abbreviation') or str(o.get('opponent_id','?')).replace('_',' ').title()} ({o.get('home_away','?')})" for o in r.get("opponents", []))
        title = f"{r.get('reason','')} · {r.get('score_status')} · {r.get('fixture_status')} · {r.get('eligibility_status')} · {r.get('source')}"
        title+=' · '+str(r.get('opponents',[]))+' · '+str(r.get('participation_source',''))
        metadata=escape(opponents)+(f'<br>{escape(status)}' if status else '')
        tiles.append(f'<div class="overview-tile overview-recent" title="{escape(title,quote=True)}"><span class="overview-label">GW{r["gameweek"]}</span><strong>{score}</strong><div class="overview-detail">{metadata}</div></div>')
    return '<div class="overview-periods">'+"".join(tiles)+"</div>"


def fixtures_html(record):
    tiles = []
    for bucket in record["buckets"]:
        items = [];bands=[]
        for fixture in bucket["fixtures"]:
            band = str(fixture.get("difficulty_band") or "unknown").lower().removeprefix("very ")
            if band not in {"favorable", "neutral", "difficult"}: band = "unknown"
            band_label='Unknown' if band=='unknown' else str(fixture.get('difficulty_band')).title()
            bands.append(band)
            title = f"{fixture.get('opponent')} · {fixture.get('difficulty_source')} · {fixture.get('difficulty_confidence')} confidence · {fixture.get('schedule_status')} · {fixture.get('provenance')}"
            status = str(fixture.get("schedule_status", ""))
            status = {"CURRENT":"", "SCHEDULE_DISAGREEMENT":"Schedule disputed", "POSTPONED":"Postponed",'ACCEPTED_RESCHEDULE':'Accepted revision'}.get(status,status.replace("_"," ").capitalize())
            classes='overview-match'+(f' overview-{band}' if len(bucket['fixtures'])>1 else '')
            opponent=fixture.get('opponent_abbreviation') or fixture.get('opponent') or fixture.get('opponent_id','?')
            items.append(f'<div class="{classes}" title="{escape(title,quote=True)}"><b>{escape(str(opponent))} ({escape(str(fixture.get("home_away","?")))})</b><div class="overview-detail">{escape(band_label)} · {number(fixture.get("difficulty"),1)}'+(f'<br>{escape(status)}' if status else '')+'</div></div>')
        body = "".join(items) or ("Blank GW" if bucket.get("blank") else "Unknown")
        tint=bands[0] if len(bands)==1 else 'unknown' if not bands else ''
        tiles.append(f'<div class="overview-tile overview-fixture'+(f' overview-{tint}' if tint else '')+f'" title="{escape(str(bucket.get("reason","")),quote=True)}"><span class="overview-label">GW{bucket["gameweek"]}</span>{body}</div>')
    return '<div class="overview-periods">'+"".join(tiles)+"</div>"


def radar_display_records(chart, player_id, player_name):
    """Translate records for the existing renderer; never recalculate ranks."""
    output = []
    for historical in (False, True):
        if historical and not chart["overlay_eligible"]: continue
        metrics = []
        for index, axis in enumerate(chart["axes"]):
            row = axis.get("historical" if historical else "current") or {}
            value = axis["historical_value" if historical else "current_value"]
            percentile = axis["historical_percentile" if historical else "current_percentile"]
            if chart.get("overlay"):
                percentile = chart["overlay"]["historical" if historical else "current"][index]
            metrics.append(dict(key=axis["axis"], label=axis["axis"], raw=value, formatted=number(value),
                                percentile=percentile, rank=row.get("competition_rank"), peer_count=row.get("eligible_peer_count",0),
                                peer_group=row.get("comparison_position","Overall"), source=row.get("percentile_label",""), low_peers=False))
        output.append(dict(player_id=player_id, player_name=player_name+(" · 2025/26" if historical else ""), metrics=metrics))
    return output


def axis_evidence(chart):
    """Expose existing publication evidence, including reasons for absent axes."""
    rows=[]
    for axis in chart['axes']:
        current=axis.get('current') or {};metric=current.get('metric_result') or {}
        reasons=tuple(dict.fromkeys((*(current.get('suppression_reasons') or ()),metric.get('reason',''))))
        rows.append({'Axis':axis['axis'],'Basis':axis['rate_basis'],'Scope':chart.get('current_scope'),
            'Value':axis['current_value'],'Numerator':metric.get('numerator'),'Denominator':metric.get('denominator'),
            'Observed subtotal':metric.get('observed_subtotal'),'Source':metric.get('source'),
            'Quality':metric.get('exactness'),'Status':metric.get('status'),
            'Coverage':f"{metric.get('observed_observations')}/{metric.get('expected_observations')}",
            'Cohort':current.get('comparison_position'),'Peers':current.get('eligible_peer_count'),
            'Percentile':axis['current_percentile'],'Rank':current.get('competition_rank'),
            'Rank eligible':current.get('sample_eligible'),'Renderer axis':axis['current_percentile'] is not None,
            'Reason':'; '.join(x for x in reasons if x),'Historical compatibility':'; '.join(axis['compatibility']['reasons'])})
    return rows
