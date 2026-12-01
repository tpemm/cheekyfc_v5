"""DS.3 read-only resolution over immutable, versioned observation snapshots."""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from hashlib import sha256
from threading import Lock
from types import MappingProxyType

from analytics.players.metric_contracts import MetricResult, finite
from analytics.players.windows import WindowScope


class State(str, Enum):
    OBSERVED = "observed"
    ZERO = "verified_zero"
    MISSING = "missing"
    INAPPLICABLE = "inapplicable"
    INCOMPLETE = "incomplete"
    CONFLICT = "conflicting"
    ESTIMATED = "estimated"


@dataclass(frozen=True, order=True)
class Unit:
    season: str
    entity: str
    period: int
    fixture: str = ""
    kind: str = "player"


@dataclass(frozen=True)
class Observation:
    unit: Unit
    metric: str
    source: str
    method: str
    value: float | str | None
    state: State
    raw_revision: str
    mapping_revision: str
    eligible_identity: bool = False
    complete: bool = False
    evidence: frozenset[str] = frozenset()
    model: str = ""
    minutes: float | None = None
    minute_method: str = ""
    anchor_revision: str = ""
    provenance: str = ""
    adapter_version: str = "observation-v1"
    observed_at: str = ""


@dataclass(frozen=True)
class Candidate:
    observation: Observation
    disposition: str
    reason: str


@dataclass(frozen=True)
class Resolution:
    unit: Unit
    metric: str
    revision: str
    selected: Observation | None
    candidates: tuple[Candidate, ...]
    state: State
    reason: str = ""
    dependencies: tuple[str, ...] = ()

    @property
    def cache_key(self):
        """Fingerprint the affected inputs without invalidating unrelated results."""
        inputs = tuple((_observation_key(candidate.observation), candidate.disposition, candidate.reason)
                       for candidate in self.candidates)
        return sha256(repr((self.unit, self.metric, self.dependencies, inputs)).encode()).hexdigest()


@dataclass(frozen=True)
class Rule:
    source: str
    method: str
    evidence: frozenset[str] = frozenset()


WHO, BZZ, U, FTX = "WHOSCORED", "BZZOIRO", "UNDERSTAT", "FANTRAX"
EVENT = frozenset({"event_integrity"})
XI = frozenset({"valid_xi"})
OUTCOMES = frozenset({"outcome_scope"})
RULES = MappingProxyType({
    "fantasy_points": (Rule(FTX, "accepted_active_overlay", frozenset({"reconciled_active"})),
                       Rule(FTX, "official_export")),
    "goal_award": (Rule(FTX, "coherent_ledger"),),
    "assist_award": (Rule(FTX, "coherent_ledger"),),
    "clean_sheet_award": (Rule(FTX, "coherent_ledger"),),
    "key_passes": (Rule(WHO, "native"),),
    "tackles_attempted": (Rule(WHO, "all_tackles", EVENT), Rule(WHO, "native_attempts")),
    "tackles_won": (Rule(WHO, "successful_tackles", EVENT),),
    "interceptions": (Rule(WHO, "events", EVENT),),
    "clearances": (Rule(WHO, "native"),),
    "shots": (Rule(WHO, "native"),),
    "shots_on_target": (Rule(BZZ, "native", OUTCOMES), Rule(WHO, "events", EVENT | OUTCOMES)),
    "saves": (Rule(WHO, "native"), Rule(BZZ, "native", OUTCOMES)),
    "goals": (Rule(WHO, "events", EVENT | OUTCOMES), Rule(BZZ, "reconciled_goals", OUTCOMES)),
    "own_goals": (Rule(WHO, "events", EVENT | OUTCOMES), Rule(BZZ, "reconciled_goals", OUTCOMES)),
    "assists": (Rule(WHO, "explicit_goal_link", EVENT), Rule(BZZ, "explicit_goal_link")),
    "starts": (Rule(FTX, "period_gp_gs"), Rule(WHO, "lineup", XI),
               Rule(BZZ, "lineup", XI), Rule(U, "native_participation")),
    "appearances": (Rule(FTX, "period_gp_gs"), Rule(WHO, "lineup_entry", EVENT),
                     Rule(BZZ, "confirmed_appearance"), Rule(U, "native_participation")),
    "minutes": (Rule(FTX, "period_minutes"), Rule(WHO, "regulation_interval", EVENT)),
    "starting_formation": (Rule(WHO, "native_formation", XI), Rule(BZZ, "native_formation", XI)),
})


@dataclass(frozen=True)
class ResolverPolicy:
    version: str = "ds2f-approved-v1"


@dataclass(frozen=True)
class ExpectedQuery:
    window: WindowScope
    support: tuple[Unit, ...]
    metric: str = "xgi"
    basis: str = "Per 90"
    output: str = "leaderboard"
    pinned_source: str = ""
    cohort: tuple[str, ...] = ()
    blank_periods: tuple[int, ...] = ()
    reference: ExpectedQuery | None = None

    def __post_init__(self):
        if self.metric not in {"xg", "xa", "xgi", "club_xg", "shot_xg", "npxg"}:
            raise ValueError("Unsupported expected metric")
        if self.basis not in {"Total", "Per 90"} or self.output not in {
            "leaderboard", "average", "comparison", "trend", "partial"
        }:
            raise ValueError("Unsupported basis or output")
        if self.pinned_source and (self.output != "partial" or self.pinned_source not in {U, BZZ}):
            raise ValueError("Only partial views can pin a supported model")
        if self.reference is not None:
            reference = self.reference
            if (self.output not in {"comparison", "trend", "partial"} or reference.reference
                    or reference.pinned_source or reference.window.season != self.window.season
                    or (reference.metric, reference.basis) != (self.metric, self.basis)
                    or set(reference.cohort or (unit.entity for unit in reference.support))
                    != set(self.cohort or (unit.entity for unit in self.support))):
                raise ValueError("Reference must use the same season, metric, basis and entities")
        if set(self.blank_periods) - set(self.window.periods):
            raise ValueError("Blank period outside window")
        if len(set(self.support)) != len(self.support) or any(
            unit.season != self.window.season or unit.period not in self.window.periods
            or unit.period in self.blank_periods or not unit.fixture
            or (self.window.match_ids and unit.fixture not in self.window.match_ids)
            or (self.cohort and unit.entity not in self.cohort) for unit in self.support
        ):
            raise ValueError("Support must be unique and inside the fixed window and cohort")


@dataclass(frozen=True)
class ModelEvaluation:
    source: str
    model: str
    missing_periods: tuple[int, ...]
    excluded: tuple[tuple[str, str], ...]
    accepted: bool
    reason: str
    reference_missing_periods: tuple[int, ...] = ()
    reference_excluded: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ExpectedResult:
    revision: str
    source: str
    model: str
    values: tuple[tuple[str, MetricResult], ...]
    points: tuple[Resolution, ...]
    evaluations: tuple[ModelEvaluation, ...]
    dependencies: tuple[str, ...]
    reference_values: tuple[tuple[str, MetricResult], ...] = ()
    reference_points: tuple[Resolution, ...] = ()


def _usable(observation):
    return (
        observation.state in {State.OBSERVED, State.ZERO}
        and observation.value is not None and observation.eligible_identity and observation.complete
        and bool(observation.raw_revision and observation.mapping_revision)
        and (observation.value != 0 or observation.state == State.ZERO)
        and (observation.state != State.ZERO or observation.value == 0)
    )


class ResolverSnapshot:
    """A pinned reader. Build a replacement before publishing it to new readers."""

    def __init__(self, observations, *, policy=ResolverPolicy()):
        self._policy = policy
        ordered = tuple(sorted(set(observations), key=_observation_key))
        self._revision = sha256(repr((policy, tuple(map(_observation_key, ordered)))).encode()).hexdigest()
        index = {}
        for row in ordered:
            index.setdefault((row.unit, row.metric), []).append(row)
        self._index = MappingProxyType({key: tuple(rows) for key, rows in index.items()})

    @property
    def revision(self):
        return self._revision

    def _result(self, unit, metric, selected, candidates, state, reason="", *, extra=()):
        rows = tuple(candidate.observation for candidate in candidates) + tuple(extra)
        dependencies = tuple(sorted({self._policy.version} | {
            revision for row in rows for revision in
            (row.raw_revision, row.mapping_revision, row.anchor_revision, row.adapter_version) if revision
        }))
        return Resolution(unit, metric, self.revision, selected, tuple(candidates), state, reason, dependencies)

    def resolve(self, unit: Unit, metric: str) -> Resolution:
        if metric == "ghost_points":
            return self._ghost(unit)
        if metric in AWARDS:
            score = self._resolve(unit, "fantasy_points")
            return self._resolve(unit, metric, anchor=score.selected.anchor_revision if score.selected else "")
        return self._resolve(unit, metric)

    def _resolve(self, unit, metric, *, anchor=None):
        rows = self._index.get((unit, metric), ())
        rules = RULES.get(metric, ())
        candidates = []
        eligible = {}
        for row in rows:
            priority = next((i for i, rule in enumerate(rules)
                             if (rule.source, rule.method) == (row.source, row.method)), None)
            reason = _rejection(row, unit, metric, rules, priority, anchor)
            if reason:
                candidates.append(Candidate(row, *reason))
            else:
                eligible.setdefault(priority, []).append(row)
        selected = None
        if eligible:
            best = min(eligible)
            authoritative_conflict = metric in AWARDS or metric == "fantasy_points"
            conflict = authoritative_conflict and len({row.value for row in eligible[best]}) > 1
            if not conflict:
                selected = eligible[best][0]
            for priority, available in eligible.items():
                for row in available:
                    disposition = "held" if conflict and priority == best else (
                        "selected" if row is selected else "alternate")
                    reason = {
                        "held": "competing official values at the same authority",
                        "selected": "highest-priority eligible observation",
                        "alternate": "eligible alternate retained",
                    }[disposition]
                    candidates.append(Candidate(row, disposition, reason))
            if conflict:
                return self._result(unit, metric, None, candidates, State.CONFLICT,
                                    "competing official values at the same authority")
        if selected:
            return self._result(unit, metric, selected, candidates, selected.state)
        state = next((state for state in (State.CONFLICT, State.INCOMPLETE, State.INAPPLICABLE,
                                          State.ESTIMATED) if any(
            item.observation.state == state for item in candidates)), State.MISSING)
        return self._result(unit, metric, None, candidates, state, "no eligible observation")

    def _ghost(self, unit):
        score = self.resolve(unit, "fantasy_points")
        anchor = score.selected.anchor_revision if score.selected else ""
        awards = tuple(self._resolve(unit, metric, anchor=anchor) for metric in AWARDS)
        evidence = score.candidates + tuple(candidate for result in awards for candidate in result.candidates)
        if not anchor or any(result.selected is None for result in awards) or any(
            item.observation.state == State.CONFLICT and item.observation.source == FTX
            for item in evidence
        ):
            state = State.CONFLICT if any(
                result.state == State.CONFLICT for result in (score, *awards)
            ) or any(item.disposition == "held" and "anchor" in item.reason for item in evidence) else State.INCOMPLETE
            return self._result(unit, "ghost_points", None, evidence, state,
                                "requires a coherent official score and all three awards")
        award_rows = tuple(result.selected for result in awards)
        ledger_revisions = {row.raw_revision for row in award_rows}
        if len(ledger_revisions) != 1 or any(
            row.mapping_revision != score.selected.mapping_revision for row in award_rows
        ):
            return self._result(unit, "ghost_points", None, evidence, State.CONFLICT,
                                "award components do not share a ledger and anchor mapping revision")
        value = score.selected.value - sum(row.value for row in award_rows)
        derived = replace(score.selected, metric="ghost_points", method="official_award_subtraction",
                          value=value, state=State.ZERO if value == 0 else State.OBSERVED)
        return self._result(unit, "ghost_points", derived, evidence, derived.state)

    def resolve_expected(self, query: ExpectedQuery) -> ExpectedResult:
        from core.services.source_expected import resolve_expected
        return resolve_expected(self, query)

    def observations(self, unit: Unit, metric: str) -> tuple[Observation, ...]:
        return self._index.get((unit, metric), ())


AWARDS = ("goal_award", "assist_award", "clean_sheet_award")


def _observation_key(row):
    return (row.unit, row.metric, row.source, row.method, repr(row.value), row.state.value,
            row.raw_revision, row.mapping_revision, row.eligible_identity, row.complete,
            tuple(sorted(row.evidence)), row.model, repr(row.minutes), row.minute_method,
            row.anchor_revision, row.provenance, row.adapter_version, row.observed_at)


def _rejection(row, unit, metric, rules, priority, anchor):
    if metric in AWARDS and (not anchor or row.anchor_revision != anchor):
        return "held", "award ledger revision does not match scoring anchor"
    if priority is None:
        if metric == "key_passes" and row.source in {BZZ, U}:
            return "source_labeled", "primary substitution held pending assist/attempt definition evidence"
        if row.method in SOURCE_LABELED_METHODS:
            return "source_labeled", "distinct native definition; cannot fill the primary metric"
        return "held", "source/method is not approved for primary substitution"
    if metric in (*AWARDS, "fantasy_points", "starts", "appearances", "minutes"):
        period_method = row.source == FTX
        if period_method and unit.fixture and "proven_fixture_attribution" not in row.evidence:
            return "held", "official period observation lacks proven fixture attribution"
        if not period_method and not unit.fixture:
            return "held", "football observation requires fixture grain"
    elif not unit.fixture:
        return "held", "football observation requires fixture grain"
    if not _usable(row):
        return "rejected", f"unusable {row.state.value} observation, attribution or coverage"
    if metric == "starting_formation" and (unit.kind != "club" or not isinstance(row.value, str)):
        return "rejected", "starting formation requires club fixture and validated shape"
    if metric != "starting_formation" and (
        not isinstance(row.value, (float, int)) or finite(row.value) is None
    ):
        return "rejected", "nonfinite numeric value"
    if not rules[priority].evidence <= row.evidence:
        return "rejected", "required method evidence is missing"
    return None


SOURCE_LABELED_METHODS = frozenset({
    "native_display_minutes", "native_integer_minutes", "raw_clearance_events",
    "native_rating", "native_momentum", "native_average_position", "native_xgot",
})


class SourceResolver:
    """In-memory publication boundary. One acquired reader pins a coherent revision."""

    def __init__(self, snapshot: ResolverSnapshot):
        self._snapshot = snapshot
        self._lock = Lock()

    def reader(self) -> ResolverSnapshot:
        with self._lock:
            return self._snapshot

    def publish(self, snapshot: ResolverSnapshot, *, replaces: str) -> None:
        with self._lock:
            if self._snapshot.revision != replaces:
                raise ValueError("Resolver revision changed before publication")
            self._snapshot = snapshot
