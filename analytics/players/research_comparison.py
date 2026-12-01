"""Pure provider/cohort/publication contracts. Metric arithmetic remains in Phase 1C."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import hashlib
import json
from types import MappingProxyType
from typing import Mapping

import pandas as pd

from analytics.players.metric_contracts import FIXED_METRICS, MetricResult, finite
from analytics.players.windows import WindowSpec
from fantrax.analytics.core.scoring_engine import parse_eligible_positions, normalize_position

VERSION = "player-comparison-v1.1"
POSITIONS = ("G", "D", "M", "F")
PROVIDERS = ("UNDERSTAT", "BZZOIRO")
EXPECTED = {"xg", "xa", "xgi", "xgot"}
SUCCESS = {"sot_rate", "pass_completion_pct", "cross_success_pct", "dribble_success_pct", "aerial_win_pct"}
NEUTRAL = SUCCESS | {"xg_per_shot", "rating", "set_piece_rank", "return_dependency", "tackles", "passes_attempted", "passes_completed", "cross_attempts", "aerial_attempts"}
LOWER = {"start_score_stddev", "dispossessions", "yellow_cards", "red_cards"}
HIGHER = {"fantasy_points", "ghost_points", "goals", "assists", "key_passes", "shots", "shots_on_target",
    "successful_dribbles", "tackles_won", "interceptions", "clearances", "aerial_wins", "clean_sheets",
    "minutes", "starts", "appearances", "floor_p10", "ceiling_p90", "median_fantasy_points_per_start", *EXPECTED}


def default_provider(metric):
    return "FANTRAX" if metric.field in {"fantasy_points","ghost_points","floor_p10","ceiling_p90","start_score_stddev","median_fantasy_points_per_start"} else "CANONICAL"


@dataclass(frozen=True)
class ComparisonMetric:
    field: str
    basis: str = "Per Start"
    direction: str | None = None
    direction_reason: str = ""
    semantic_version: str = "1"

    def __post_init__(self):
        if self.basis not in {"Total", "Per Start", "Per Appearance", "Per GW", "Per 90", "Natural"}:
            raise ValueError("Unsupported comparison rate basis")
        if self.field in FIXED_METRICS and self.basis!="Natural":
            raise ValueError("Ratios, percentages, ratings and ranks require their Natural basis")
        if self.direction not in {None, "higher", "lower", "neutral"}:
            raise ValueError("Invalid ranking direction")
        if self.direction is not None and not self.direction_reason:
            raise ValueError("An explicit direction requires its interpretation")

    @property
    def key(self):
        return f"{self.field}:{self.basis}"

    @property
    def resolved_direction(self):
        if self.direction is not None: return self.direction
        if self.field in NEUTRAL: return "neutral"
        if self.field in LOWER: return "lower"
        if self.field in HIGHER: return "higher"
        return "neutral"


@dataclass(frozen=True)
class ComparisonQuery:
    season: str = "2627"
    window: WindowSpec = WindowSpec()
    metrics: tuple[ComparisonMetric, ...] = (ComparisonMetric("fantasy_points"), ComparisonMetric("ghost_points"))
    position: str | None = None
    provider_policy: str = "common"
    as_of: str | None = None
    include_estimated_ghost: bool = False
    methodology_version: str = VERSION
    cohort_kind: str = "position"

    def __post_init__(self):
        if self.cohort_kind not in {"position","league"}:raise ValueError("Cohort kind must be position or league")
        if self.position is not None and self.position not in POSITIONS: raise ValueError("Comparison position must be G/D/M/F")
        if self.provider_policy not in {"common", *PROVIDERS}: raise ValueError("Unknown provider policy")
        if not self.metrics or len({m.key for m in self.metrics}) != len(self.metrics): raise ValueError("Unique metrics required")

    @property
    def signature(self):
        return hashlib.sha256(json.dumps(asdict(self),sort_keys=True).encode()).hexdigest()[:24]


@dataclass(frozen=True)
class PlayerIdentity:
    player_id: str
    player_name: str
    positions: tuple[str, ...]
    default_position: str | None
    historical_player_id: str | None = None


def identities_from_frame(frame):
    """Union Fantrax eligibility, never tactical roles, with one identity per ID."""
    identities=[]
    source=frame[frame.fantrax_player_id.notna()].copy()
    source["fantrax_player_id"]=source.fantrax_player_id.astype(str).str.strip("*")
    for pid, group in source.groupby("fantrax_player_id",sort=True):
        positions=set()
        for value in group.get("fantrax_position",pd.Series(dtype=str)):
            positions.update(parse_eligible_positions(value))
        eligible=tuple(p for p in POSITIONS if p in positions)
        preferred=[normalize_position(value) for value in group.get("canonical_position",pd.Series(dtype=str))]
        default=next((p for p in preferred if p in eligible),eligible[0] if eligible else None)
        names=group.get("player_name",pd.Series(dtype=str)).dropna().astype(str)
        old=group.get("historical_fantrax_player_id",group.get("historical_player_id",pd.Series(dtype=str))).dropna().astype(str)
        identities.append(PlayerIdentity(pid,names.iloc[0] if len(names) else pid,eligible,default,old.iloc[0].strip("*") if len(old) else None))
    return tuple(identities)


@dataclass(frozen=True)
class SampleEvidence:
    starts: float | None = None
    appearances: float | None = None
    compatible_minutes: float | None = None
    eligible_periods: float | None = None
    attempts: float | None = None
    individual_scored_starts: float | None = None
    complete_compatible_minutes: bool = True


@dataclass(frozen=True)
class MetricEvidence:
    result: MetricResult
    sample: SampleEvidence
    provider: str = "FANTRAX"
    semantics: str = "starter-only-v1"
    rule_version: str = ""
    model_version: str = ""


def publication_eligibility(metric, evidence, *, include_estimated_ghost=False):
    reasons=[]
    if evidence is None: return False,("No metric observation",)
    r,s=evidence.result,evidence.sample
    if finite(r.value) is None: reasons.append(r.reason or "Metric unavailable")
    if r.semantic_version!=metric.semantic_version:reasons.append("Metric semantic version differs from the query")
    if r.status!="complete": reasons.append("Complete relevant coverage required")
    if r.exactness=="unverified": reasons.append("Unverified authority or minutes")
    if metric.field=="xgot": reasons.append("xGOT eligible-shot coverage and zero semantics not validated")
    if metric.field=="ghost_points" and r.exactness=="estimated" and not include_estimated_ghost:
        reasons.append("Estimated Ghost excluded from default published rankings")
    def require(value, minimum, label):
        if value is None or value<minimum: reasons.append(f"Requires {minimum:g} {label}; observed {value if value is not None else 'unknown'}")
    if metric.field in {"floor_p10","ceiling_p90"}:
        require(s.individual_scored_starts,10,"individually scored starts")
    elif metric.field in {"start_score_stddev","median_fantasy_points_per_start"}:
        require(s.starts,5,"proven starts")
        require(s.individual_scored_starts,5,"individually scored starts")
    elif metric.field in SUCCESS:
        require(s.appearances,5,"compatible appearances")
        require(s.compatible_minutes,450,"compatible minutes")
        require(s.attempts,20,"compatible attempts")
        if not s.complete_compatible_minutes: reasons.append("Incomplete compatible minutes for ratio sample")
    elif metric.basis=="Per Start": require(s.starts,5,"proven starts")
    elif metric.basis=="Per Appearance": require(s.appearances,5,"proven appearances")
    elif metric.basis=="Per GW": require(s.eligible_periods,5,"eligible completed periods")
    elif metric.basis=="Per 90":
        require(s.compatible_minutes,450,"compatible minutes")
        require(s.appearances,5,"compatible appearances")
        if not s.complete_compatible_minutes: reasons.append("Incomplete compatible-minute sample")
    return not reasons,tuple(dict.fromkeys(reasons))


def resolve_percentiles(values, direction):
    """The one publication resolver: average-rank percentile + competition rank."""
    raw=pd.to_numeric(values,errors="coerce")
    raw=raw.where(raw.map(lambda value:finite(value) is not None))
    output=pd.DataFrame({"value":raw,"percentile":float("nan"),"competition_rank":float("nan")})
    n=int(raw.count())
    average=float(raw.mean()) if n>=10 else None
    if n>=20 and direction in {"higher","lower"}:
        output["percentile"]=raw.rank(method="average",pct=True,ascending=direction=="higher")*100
        output["competition_rank"]=raw.rank(method="min",ascending=direction=="lower")
    return output,n,average


@dataclass(frozen=True)
class PreparedPopulation:
    query: ComparisonQuery
    identities: tuple[PlayerIdentity, ...]
    evidence: Mapping
    preferred_providers: Mapping
    source_signature: str
    scope_label: str
    scope_id: str
    eligibility_reference: str = "season Fantrax eligibility snapshot"

    def __post_init__(self):
        if len({p.player_id for p in self.identities})!=len(self.identities): raise ValueError("Duplicate prepared identity")
        methods={}
        for (pid,key,provider),e in self.evidence.items():
            if e.result.season!=self.query.season:raise ValueError("Mixed seasons in prepared population")
            if self.query.window.kind not in {"appearances","starts","team_matches"} and e.result.scope_id!=self.scope_id:raise ValueError("Mixed query scopes in prepared population")
            if finite(e.result.value) is not None:
                methods.setdefault((key,provider),set()).add((e.semantics,e.result.semantic_version,
                    e.result.methodology_version,e.rule_version,e.model_version))
        if any(len(values)>1 for values in methods.values()):raise ValueError("Mixed metric semantics within one cohort")
        object.__setattr__(self,"evidence",MappingProxyType(dict(self.evidence)))
        object.__setattr__(self,"preferred_providers",MappingProxyType(dict(self.preferred_providers)))


class ComparisonService:
    """Selection never rebuilds metrics or changes the underlying peer population."""
    def __init__(self,population):
        self.population=population
        self.identities={p.player_id:p for p in population.identities}
        self._cohort_cache={}
        self.cohort_preparations=0

    def cohort_ids(self,position):
        if position=="Overall":return tuple(p.player_id for p in self.population.identities if p.positions)
        if position not in POSITIONS: raise ValueError("Unknown comparison position")
        return tuple(p.player_id for p in self.population.identities if position in p.positions)

    def _evidence(self,pid,metric,provider):
        return self.population.evidence.get((pid,metric.key,provider))

    def benchmark(self,metric,position,provider):
        key=(self.population.query.signature,position,metric.key,provider,self.population.source_signature,VERSION)
        if key not in self._cohort_cache:
            self.cohort_preparations+=1
            eligible={}
            for pid in self.cohort_ids(position):
                e=self._evidence(pid,metric,provider)
                ready,_=publication_eligibility(metric,e,include_estimated_ghost=self.population.query.include_estimated_ghost)
                if ready:eligible[pid]=e.result.value
            ranks,n,average=resolve_percentiles(pd.Series(eligible,dtype=float),metric.resolved_direction)
            qualified="" if n>=20 else "Small cohort: percentiles/ranks suppressed" if n>=10 else "Fewer than ten eligible peers: benchmarks suppressed"
            self._cohort_cache[key]=(ranks,n,average,qualified)
        ranks,n,average,qualified=self._cohort_cache[key]
        return ranks.copy(),n,average,qualified

    def _common_provider(self,ids,metric):
        if metric.field not in EXPECTED:return default_provider(metric),""
        candidates=PROVIDERS if self.population.query.provider_policy=="common" else (self.population.query.provider_policy,)
        valid=[]
        for provider in candidates:
            evidence=[self._evidence(pid,metric,provider) for pid in ids]
            if all(e is not None and finite(e.result.value) is not None and e.result.status=="complete" for e in evidence):
                valid.append((sum(e.result.observed_observations for e in evidence),provider=="BZZOIRO",provider))
        if valid:return max(valid)[2],""
        return None,"No common provider has complete relevant coverage for every selected player"

    def _rows(self,ids):
        query=self.population.query
        rows=[]
        for metric in query.metrics:
            provider,provider_reason=self._common_provider(ids,metric)
            metric_rows=[]
            for pid in ids:
                identity=self.identities[pid]
                position="Overall" if query.cohort_kind=="league" else query.position or identity.default_position
                position_eligible=bool(identity.positions) if position=="Overall" else position in identity.positions
                preferred=self.population.preferred_providers.get((pid,metric.key),default_provider(metric) if metric.field not in EXPECTED else "MISSING")
                chosen=provider or (query.provider_policy if metric.field in EXPECTED and query.provider_policy in PROVIDERS else preferred)
                evidence=self._evidence(pid,metric,chosen)
                ready,reasons=publication_eligibility(metric,evidence,include_estimated_ghost=query.include_estimated_ghost)
                sample_ready=ready
                reasons=list(reasons)
                if not position_eligible:
                    ready=False;reasons.append("Selected position is not in this player's Fantrax eligibility")
                ranks,n,average,cohort_reason=self.benchmark(metric,position,chosen) if position in (*POSITIONS,"Overall") else (pd.DataFrame(),0,None,"No eligible comparison position")
                if provider_reason:ready=False;reasons.append(provider_reason)
                if metric.resolved_direction=="neutral":reasons.append("No default positive/negative interpretation")
                if cohort_reason:reasons.append(cohort_reason)
                published=ready and n>=20 and metric.resolved_direction!="neutral" and pid in ranks.index
                percentile=finite(ranks.loc[pid,"percentile"]) if published else None
                rank=finite(ranks.loc[pid,"competition_rank"]) if published else None
                alternatives={}
                for alternative in PROVIDERS if metric.field in EXPECTED else (default_provider(metric),):
                    ev=self._evidence(pid,metric,alternative)
                    alternatives[alternative]=asdict(ev) if ev is not None else None
                metric_rows.append({"player_id":pid,"player_name":identity.player_name,"eligible_positions":identity.positions,
                    "comparison_position":position,"metric":metric.field,"rate_basis":metric.basis,"scope_label":self.population.scope_label,
                    "value":evidence.result.value if evidence else None,"provider":chosen,"common_provider":provider,
                    "preferred_provider":preferred,"metric_result":evidence.result.to_dict() if evidence else None,
                    "sample":asdict(evidence.sample) if evidence else None,"sample_eligible":sample_ready,"comparison_eligible":ready,
                    "comparison_status":"published" if published else "raw_only",
                    "position_average":average if not provider_reason and position_eligible else None,
                    "cohort_kind":query.cohort_kind,
                    "average_kind":"arithmetic mean of eligible player values","percentile":percentile,
                    "competition_rank":rank,"eligible_peer_count":n,"benchmark_scope_id":self.population.scope_id,
                    "percentile_label":f"Within {query.season} · {self.population.scope_label} · {position} · {chosen}",
                    "suppression_reasons":tuple(dict.fromkeys(reasons)),"alternatives":alternatives,"best_in_selection":False})
            # Do not silently choose a winner among a changed eligible subset.
            if metric.resolved_direction!="neutral" and all(r["percentile"] is not None for r in metric_rows):
                best=(max if metric.resolved_direction=="higher" else min)(r["value"] for r in metric_rows)
                for row in metric_rows:row["best_in_selection"]=row["value"]==best
            rows.extend(metric_rows)
        return rows

    def compare(self,player_ids):
        ids=tuple(str(pid) for pid in player_ids)
        if not 2<=len(ids)<=5 or len(set(ids))!=len(ids): raise ValueError("Compare two to five distinct players")
        if any(pid not in self.identities for pid in ids): raise ValueError("Unknown player identity")
        return {"query":asdict(self.population.query),"query_id":self.population.query.signature,
            "scope_id":self.population.scope_id,"scope_label":self.population.scope_label,
            "source_signature":self.population.source_signature,"methodology_version":VERSION,
            "eligibility_reference":self.population.eligibility_reference,
            "cohort_definition":"Full season Fantrax eligibility population; independent of selected IDs and UI filters",
            "population_size":len(self.identities),"rows":self._rows(ids)}

    def inspect(self,player_id):
        if player_id not in self.identities:raise ValueError("Unknown player identity")
        return self._rows((player_id,))


def cross_season_comparison(current,historical):
    """Compare already prepared rows; independent percentiles never imply identical populations."""
    if len(current)!=len(historical):raise ValueError("Cross-season metric query length differs")
    output=[]
    for now,then in zip(current,historical):
        if (now["metric"],now["rate_basis"])!=(then["metric"],then["rate_basis"]):raise ValueError("Cross-season metric query mismatch")
        a=now["alternatives"].get(now["provider"]);b=then["alternatives"].get(then["provider"])
        reasons=[]
        if not a or not b:reasons.append("Missing comparison evidence")
        else:
            if a["semantics"]!=b["semantics"]:reasons.append("Different metric semantics")
            if now["provider"]!=then["provider"]:reasons.append("Different provider models")
            if now["provider"]=="CANONICAL":
                def source_families(evidence):
                    families=set()
                    for source,count in evidence["result"]["source_counts"]:
                        known=next((name for name in ("FANTRAX","WHOSCORED","UNDERSTAT","BZZOIRO") if name in source.upper()),None)
                        families.add(known or "UNVERIFIED")
                    return families
                first,second=source_families(a),source_families(b)
                if len(first)!=1 or first!=second or "UNVERIFIED" in first:
                    reasons.append("Native source-definition compatibility unverified")
            if now["metric"] in EXPECTED and (not a["model_version"] or a["model_version"]!=b["model_version"]):reasons.append("Provider model version compatibility unverified")
            if now["metric"] in {"fantasy_points","ghost_points","floor_p10","ceiling_p90","start_score_stddev","median_fantasy_points_per_start"} and (not a["rule_version"] or "unverified" in a["rule_version"] or a["rule_version"]!=b["rule_version"]):reasons.append("Scoring/methodology compatibility unverified")
            if a["result"]["semantic_version"]!=b["result"]["semantic_version"]:reasons.append("Different semantic versions")
            if a["result"]["status"]!="complete" or b["result"]["status"]!="complete":reasons.append("Incomplete or qualified sample")
        if now["rate_basis"]=="Total" and now["scope_label"]!=then["scope_label"]:reasons.append("Different accumulation windows")
        compatible=not reasons and finite(now["value"]) is not None and finite(then["value"]) is not None
        output.append({"metric":now["metric"],"rate_basis":now["rate_basis"],"current_value":now["value"],"historical_value":then["value"],
            "raw_difference":now["value"]-then["value"] if compatible else None,"raw_comparable":compatible,
            "reasons":tuple(reasons),"current_percentile":now["percentile"],"historical_percentile":then["percentile"],
            "current_population_label":now["percentile_label"],"historical_population_label":then["percentile_label"],
            "interpretation":"Separate within-season relative standings; populations differ"})
    return output
