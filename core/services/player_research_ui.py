"""Thin website adapters: approved fields map to Phase 1C/1D, never new formulas."""
from dataclasses import replace
from functools import cached_property, lru_cache

import pandas as pd

from analytics.players.metric_contracts import finite
from analytics.players.research_comparison import (
    ComparisonMetric as Metric, ComparisonQuery, ComparisonService, EXPECTED,
    default_provider, publication_eligibility, cross_season_comparison,
)
from analytics.players.windows import WindowSpec
from core.services.player_comparison import load_comparison_service

BASES=("Total","Per Appearance","Per Start","Per 90")
COUNTS=("goals","assists","clean_sheets","key_passes","shots_on_target","successful_dribbles",
    "tackles_won","interceptions","clearances","aerial_wins","accurate_crosses")
NATURAL=("appearances","starts","substitute_appearances","minutes","minutes_per_start","minutes_per_substitute_appearance","minutes_per_team_match",
    "starts_among_appearances","starts_per_team_match","median_fantasy_points_per_start","floor_p10","ceiling_p90",
    "start_score_stddev","return_dependency")
UI_METRICS=tuple([Metric(f,b) for f in ("fantasy_points","ghost_points",*COUNTS,*sorted(EXPECTED)) for b in BASES]
    +[Metric(f,"Natural") for f in NATURAL]+[Metric("minutes","Per Appearance")]+[Metric(f,"Per GW") for f in ("fantasy_points","ghost_points")])
FIELD_MAP={}
for prefix in ("current","historical"):
    for field in ("fantasy_points","ghost_points",*COUNTS,*EXPECTED):
        stem={"fantasy_points":"points","ghost_points":"ghost","aerial_wins":"aerials_won"}.get(field,field)
        FIELD_MAP[f"{prefix}_{'fantasy_points' if field=='fantasy_points' else 'ghost_points' if field=='ghost_points' else stem}"]=Metric(field,"Total")
        for suffix,basis in (("per_game","Per Appearance"),("per_appearance","Per Appearance"),("per_start","Per Start"),("per_90","Per 90")):
            FIELD_MAP[f"{prefix}_{stem}_{suffix}"]=Metric(field,basis)
    for alias,field in (("appearances","appearances"),("starts","starts"),("minutes","minutes"),("start_percentage","starts_among_appearances"),
            ("minutes_per_start","minutes_per_start")):
        FIELD_MAP[f"{prefix}_{alias}"]=Metric(field,"Natural")
    for field in ("points","ghost"):FIELD_MAP[f"{prefix}_{field}_per_gw"]=Metric("fantasy_points" if field=="points" else "ghost_points","Per GW")
    FIELD_MAP[f"{prefix}_minutes_per_game"]=Metric("minutes","Per Appearance")
    FIELD_MAP[f"{prefix}_minutes_per_substitute_appearance"]=Metric("minutes_per_substitute_appearance","Natural")


def research_service(root,window="Season",season="2627",*,as_of=None):
    # One bounded standard population per season/window, independent of player,
    # provider selection, comparison position and visible list filters.
    return load_comparison_service(root,ComparisonQuery(season=season,window=WindowSpec.from_label(window),metrics=UI_METRICS,as_of=as_of))


class ResearchUI:
    def __init__(self,root,window="Season",provider="BZZOIRO",position=None,*,as_of=None):
        self.root=root;self.window=window;self.provider=provider;self.position=position
        self.as_of=as_of
        self._history=None

    @cached_property
    def service(self):
        return research_service(self.root,self.window,as_of=self.as_of)

    @property
    def history(self):
        if self._history is None:self._history=research_service(self.root,"Season","2526",as_of=getattr(self,'as_of',None))
        return self._history

    def historical_id(self,pid):
        identity=self.service.identities.get(str(pid))
        return (identity.historical_player_id or identity.player_id) if identity else str(pid)

    def selected_service(self,metrics,*,historical=False,position=None,cohort_kind="position"):
        service=self.history if historical else self.service
        return _selected_service(service,tuple(dict.fromkeys(metrics)),position or self.position,self.provider if not historical else "UNDERSTAT",cohort_kind)

    def evidence(self,pid,metric,*,historical=False):
        service=self.history if historical else self.service
        if historical:pid=self.historical_id(pid)
        provider=("UNDERSTAT" if historical else self.provider) if metric.field in EXPECTED else default_provider(metric)
        return service.population.evidence.get((str(pid),metric.key,provider))

    def field_value(self,pid,field):
        metric=FIELD_MAP.get(field)
        if metric is None:return None
        e=self.evidence(pid,metric,historical=field.startswith("historical_"))
        return e.result.value if e else None

    def overlay(self,frame,*,historical=False,database=False):
        prefix="historical_" if historical else "current_"
        payload={field:[self.field_value(str(pid),field) for pid in frame.fantrax_player_id] for field in FIELD_MAP if field.startswith(prefix)}
        if not historical:
            for field in ("xg","xa","xgi","xgot"):
                metric=Metric(field,"Total")
                evidence=[self.evidence(str(pid),metric) for pid in frame.fantrax_player_id]
                payload[field+"_provider"]=[self.provider]*len(frame)
                payload[field+"_observations"]=[e.result.observed_observations if e else 0 for e in evidence]
                if field=="xgot":payload[field]=[e.result.value if e else None for e in evidence]
            payload["Research coverage"]=[self.compact_caption(str(pid), database=database) for pid in frame.fantrax_player_id]
        out=frame.drop(columns=list(payload),errors="ignore").copy()
        return pd.concat([out,pd.DataFrame(payload,index=out.index)],axis=1)

    def database_overlay(self, frame):
        """Apply descriptive facts without changing comparison or percentile evidence."""
        from core.services.player_database import database_facts

        output = self.overlay(frame, database=True)
        as_of = self.service.population.query.as_of
        expected, participation = database_facts(self.root, self.window, self.provider, as_of)
        for index, pid in output.fantrax_player_id.astype(str).items():
            sample = participation.get(pid)
            details = []
            for field, (total, rate) in expected.get(pid, {}).items():
                output.at[index, f"current_{field}"] = total.observed_subtotal
                output.at[index, f"current_{field}_per_90"] = rate.value
                known = max(total.expected_observations, sample["appearances"] if sample else 0)
                details.append(f"{self.provider} {field[0]}{field[1].upper()} "
                               f"{total.observed_observations}/{known} apps · "
                               f"{rate.observed_observations} paired · {rate.denominator or 0:g} min")
            if sample:
                for column, field in (("current_appearances", "appearances"), ("current_starts", "starts")):
                    value = output.at[index, column]
                    if pd.isna(value) or sample[field] > value:
                        output.at[index, column] = sample[field]
                points = sample["appearance_points"]
                existing = self.evidence(pid, Metric("fantasy_points", "Per Appearance"))
                prior_count = existing.result.denominator if existing else None
                if points["value"] is not None and (
                    pd.isna(output.at[index, "current_points_per_game"]) or points["covered"] > (prior_count or 0)
                ):
                    output.at[index, "current_points_per_game"] = points["value"]
                details.append(f"Participation {sample['covered']}/{sample['requested']} GWs verified")
            else:
                details.append("Matching or native participation coverage unavailable")
            details.insert(0, " · ".join(f"{int(value)} {label}" for column, label in
                (("current_appearances", "apps"), ("current_starts", "starts"))
                if pd.notna(value := output.at[index, column])) or "Participation unknown")
            if sample:
                if points["covered"]:
                    shown_apps = int(output.at[index, "current_appearances"])
                    details.append(f"Fantrax period points cover {points['covered']} of {shown_apps} appearances")
            if details:
                output.at[index, "Research coverage"] += " | " + " | ".join(details)
        return output


    def compact_caption(self,pid,*,database=False):
        ghost=self.evidence(pid,Metric("ghost_points","Per Start"));expected=self.evidence(pid,Metric("xg","Per 90"))
        starts=self.evidence(pid,Metric("starts","Natural"))
        fp90=self.evidence(pid,Metric("fantasy_points","Per 90"));ghost90=self.evidence(pid,Metric("ghost_points","Per 90"));gw=self.evidence(pid,Metric("fantasy_points","Per GW"))
        if database:
            return (f"Ghost / Start {ghost.result.exactness if ghost and ghost.result.value is not None else 'unavailable'}"
                    f" · Ghost / 90 {ghost90.result.exactness if ghost90 and ghost90.result.value is not None else 'unavailable'}"
                    " · Ghost / GW has no verified eligible-period sample")
        return f"{starts.result.value if starts else '—'} starts · Ghost {ghost.result.exactness if ghost else 'missing'} · /90 mins FP {fp90.result.denominator if fp90 else '—'}, Ghost {ghost90.result.denominator if ghost90 else '—'} · /GW {gw.result.denominator if gw else '—'} eligible (qualified where intervals missing) · {self.provider} xG {expected.result.observed_observations if expected else 0}/{expected.result.expected_observations if expected else 0}, {expected.result.denominator if expected else '—'}m"

    def rows(self,pid,metrics,*,historical=False):
        pid=self.historical_id(pid) if historical else str(pid)
        service=self.selected_service(metrics,historical=historical) if metrics else None
        return service.inspect(pid) if service is not None and pid in service.identities else []

    def caption(self,pid):
        parts=[]
        for field in ("current_points_per_start","current_ghost_per_start","current_xg_per_90"):
            metric=FIELD_MAP[field];e=self.evidence(pid,metric)
            if e:
                ready,reasons=publication_eligibility(metric,e)
                r=e.result
                parts.append(f"{metric.field}: {r.denominator if r.denominator is not None else '—'} {r.denominator_unit}; {r.observed_observations}/{r.expected_observations} covered; {r.source}; {r.exactness}; {r.status}"+("; insufficient/qualified sample" if not ready else ""))
        return self.service.population.scope_label+" · "+" | ".join(parts)

    def records(self,players,axes,*,historical=False):
        """Keep the existing radar shape; only shared-qualified axes can be plotted."""
        metrics=tuple(dict.fromkeys(FIELD_MAP[field] for _,field in axes if field in FIELD_MAP))
        service=self.selected_service(metrics,historical=historical) if metrics else None
        ids=[self.historical_id(str(p.fantrax_player_id)) if historical else str(p.fantrax_player_id) for p in players.itertuples()]
        known=[pid for pid in ids if service is not None and pid in service.identities]
        rows=service.compare(known)["rows"] if 2<=len(known)<=5 else [row for pid in known for row in service.inspect(pid)]
        lookup={(r["player_id"],r["metric"],r["rate_basis"]):r for r in rows}
        records=[]
        for (_,player),pid in zip(players.iterrows(),ids):
            values=[]
            for label,field in axes:
                metric=FIELD_MAP.get(field);r=lookup.get((pid,metric.field,metric.basis)) if metric else None
                raw=r["value"] if r else None
                values.append({"key":label,"label":label,"raw":raw,"formatted":"—" if finite(raw) is None else f"{raw:,.2f}",
                    "percentile":r["percentile"] if r else None,"rank":r["competition_rank"] if r else None,
                    "peer_count":r["eligible_peer_count"] if r else 0,"peer_group":r["comparison_position"] if r else "Unavailable",
                    "source":r["percentile_label"] if r else "No approved shared definition", "low_peers":bool(r and r["eligible_peer_count"]<20),
                    "diagnostics":r})
            records.append({"player_id":pid,"player_name":str(player.player_name)+(" · 2025/26" if historical else ""),"metrics":values})
        if historical and metrics:
            from analytics.players.overview_records import strict_compatibility
            current=self.selected_service(metrics)
            for record,player in zip(records,players.itertuples()):
                pid=str(player.fantrax_player_id)
                now={(r["metric"],r["rate_basis"]):r for r in current.inspect(pid)} if pid in current.identities else {}
                for item in record["metrics"]:
                    old=item.get("diagnostics");key=(old["metric"],old["rate_basis"]) if old else None
                    compatibility=strict_compatibility(now.get(key),old)
                    item["compatibility"]=compatibility
                    if not compatibility["compatible"] or now.get(key,{}).get("percentile") is None:
                        item["percentile"]=None;item["rank"]=None
                if sum(item["percentile"] is not None for item in record["metrics"])<3:
                    record["overlay_eligible"]=False
                    record["overlay_reason"]="Fewer than three strictly compatible, commonly qualified axes"
                    for item in record["metrics"]:item["percentile"]=None;item["rank"]=None
                else:record["overlay_eligible"]=True
        return records

    def overview_cards(self,player_id):
        from analytics.players.overview_records import kpi_records
        from core.services.player_overview import overview_expected_bzzoiro, overview_participation
        rows = kpi_records(self, str(player_id))
        evidence = overview_participation(self.root, str(player_id), self.window,
                                          as_of=self.service.population.query.as_of)
        if evidence is not None:
            for row in rows:
                if row["metric_id"] in {"starts", "minutes_per_start", "xgi", "fantasy_points"}:
                    row["native_participation"] = evidence
        if self.provider == "BZZOIRO":
            expected = overview_expected_bzzoiro(
                self.root, str(player_id), self.window, as_of=self.service.population.query.as_of)
            if expected is not None:
                next(row for row in rows if row["metric_id"] == "xgi")["expected_display"] = expected
        expected_card = next(row for row in rows if row["metric_id"] == "xgi")
        components = expected_card.get("expected_display", {}).get("components")
        if components is None:
            components = {}
            for field in ("xg", "xa"):
                evidence = self.evidence(str(player_id), Metric(field, "Per 90"))
                if evidence is not None:
                    result = evidence.result
                    components[field] = {"value": result.value, "denominator": result.denominator,
                        "coverage": {"observed": result.observed_observations, "expected": result.expected_observations}}
        expected_card["display_components"] = components
        return rows

    def performance_trends(self,player_id,*,season="2627",recent=5,horizon=5,opponent_recent=None,venue='All'):
        """Independent local scope. Never consumes/mutates the global UI window."""
        from core.services.player_trends import performance_records
        return performance_records(self.root,str(player_id),season=season,recent=recent,horizon=horizon,
            provider=self.provider,position=self.position,opponent_recent=opponent_recent,
            venue=venue,as_of=getattr(self,'as_of',None))

    def overview_radars(self,player_id,mode="Position"):
        from analytics.players.overview_records import radar_records
        return radar_records(self,str(player_id),mode)

    def overview_scoring(self,player_id):
        from core.services.player_overview import scoring_context
        return scoring_context(self.root,str(player_id),self.window,as_of=self.service.population.query.as_of)

    def recent_tiles(self,player_id,n=5,*,season="2627",as_of=None,membership=None):
        from core.services.player_overview import recent_tiles
        return recent_tiles(self.root,str(player_id),n=n,season=season,as_of=as_of if as_of is not None else getattr(self,'as_of',None),membership=membership)

    def fixture_tiles(self,player_id,n=5,*,as_of=None):
        from core.services.player_overview import fixture_tiles
        return fixture_tiles(self.root,str(player_id),n=n,as_of=as_of if as_of is not None else getattr(self,'as_of',None))

    def historical_table(self,pid,fields):
        current=self.rows(pid,[FIELD_MAP[a] for _,a,b in fields])
        previous=self.rows(pid,[FIELD_MAP[b] for _,a,b in fields],historical=True)
        if not previous:return pd.DataFrame({"Metric":[label for label,_,_ in fields],"Current":[r["value"] for r in current],"2526":None,"Compatibility":"Historical identity unavailable"})
        rows=cross_season_comparison(current,previous)
        return pd.DataFrame([{"Metric":label,"Current window":r["current_value"],"2526 Full Season":r["historical_value"],
            "Difference":r["raw_difference"],"Compatibility":"Compatible definitions" if r["raw_comparable"] else "; ".join(r["reasons"])} for (label,_,_),r in zip(fields,rows)])


@lru_cache(maxsize=48)
def _selected_service(service,metrics,position,provider,cohort_kind="position"):
    # Views share the actual cohort cache for an identical query, rather than
    # rebuilding prepared datasets when a player or list filter changes.
    query=replace(service.population.query,metrics=metrics,position=position,provider_policy=provider,cohort_kind=cohort_kind)
    return ComparisonService(replace(service.population,query=query))
