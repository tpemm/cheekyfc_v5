"""Expected-model selection on fixed, independently supplied opportunity support."""
from collections import defaultdict
from dataclasses import replace

from analytics.players.metric_contracts import MetricResult, finite
from core.services.source_resolver import (
    BZZ, U, Candidate, ExpectedResult, ModelEvaluation, State, _usable,
)


def _point(snapshot, query, unit, source, model):
    fields = ("xg", "xa") if query.metric == "xgi" else (query.metric,)
    candidates = []
    components = []
    for field in fields:
        rows = snapshot.observations(unit, field)
        eligible = [row for row in rows if (
            (row.source, row.model) == (source, model) and model
            and row.method == "native_expected" and _usable(row)
            and isinstance(row.value, (int, float)) and finite(row.value) is not None and row.value >= 0
            and (query.basis != "Per 90" or (
                finite(row.minutes) is not None and row.minutes >= 0 and row.minute_method))
        )]
        # Duplicate representations can agree, but incompatible revisions or value
        # support cannot be collapsed to an arbitrary component.
        unique = {(row.value, row.minutes, row.minute_method, row.raw_revision,
                   row.mapping_revision) for row in eligible}
        selected = eligible[0] if len(unique) == 1 else None
        for row in rows:
            if row is selected:
                disposition, reason = "selected", "eligible chosen-model component"
            elif row in eligible and selected is None:
                disposition, reason = "held", "ambiguous component observations"
            elif (row.source, row.model) != (source, model):
                disposition, reason = "alternate", "outside chosen model tuple"
            else:
                disposition, reason = "rejected", "duplicate or unusable observation/support"
            candidates.append(Candidate(row, disposition, reason))
        components.append(selected)

    selected = None
    reason = "missing eligible model component"
    state = State.MISSING
    if all(components):
        selected = components[0]
        if len(components) == 2:
            xg, xa = components
            compatible = xg.mapping_revision == xa.mapping_revision
            if query.basis == "Per 90":
                compatible &= (xg.minutes, xg.minute_method) == (xa.minutes, xa.minute_method)
            if compatible:
                value = xg.value + xa.value
                selected = replace(xg, metric="xgi", method="paired_xg_xa",
                                   value=value, state=State.ZERO if value == 0 else State.OBSERVED)
            else:
                selected = None
                state, reason = State.INCOMPLETE, "xG/xA mapping or paired minute support differs"
    if selected is None:
        active = [item for item in candidates if (item.observation.source, item.observation.model)
                  == (source, model)]
        if any(item.disposition == "held" or item.observation.state == State.CONFLICT for item in active):
            state, reason = State.CONFLICT, "conflicting chosen-model observations"
        elif state == State.MISSING:
            state = next((kind for kind in (State.INCOMPLETE, State.INAPPLICABLE, State.ESTIMATED)
                          if any(item.observation.state == kind for item in active)), State.MISSING)
    return snapshot._result(unit, query.metric, selected, candidates,
                            selected.state if selected else state, "" if selected else reason)


def _evaluate(snapshot, query, source, models):
    model = next(iter(models)) if len(models) == 1 else ""
    points = tuple(_point(snapshot, query, unit, source, model) for unit in query.support)
    covered = {point.unit.period for point in points if point.selected}
    missing = tuple(sorted(set(query.window.periods) - set(query.blank_periods) - covered))
    cohort = {entity: [] for entity in sorted(query.cohort)}
    for point in points:
        cohort.setdefault(point.unit.entity, []).append(point)
    excluded = {}
    results = []
    benchmark = query.output in {"leaderboard", "average"}
    for entity, expected in cohort.items():
        available = [point.selected for point in expected if point.selected]
        per90 = query.basis == "Per 90"
        minutes = sum(row.minutes for row in available) if per90 else None
        if not available or len(available) != len(expected):
            excluded[entity] = "missing or incomplete player support"
        elif per90 and (minutes <= 0 or len({row.minute_method for row in available}) != 1):
            excluded[entity] = "incompatible minute denominator"
        elif benchmark and per90 and (len(available) < 5 or minutes < 450):
            excluded[entity] = "requires five appearances and 450 compatible minutes"
        if not available or (entity in excluded and query.output != "partial"):
            continue
        numerator = sum(row.value for row in available)
        value = numerator
        if per90:
            value = 90 * numerator / minutes if (
                minutes > 0 and len({row.minute_method for row in available}) == 1) else None
        partial = bool(missing or entity in excluded)
        results.append((entity, MetricResult(
            query.metric, query.window.season, query.window.scope_id, value,
            numerator, minutes if per90 else None, "minutes" if per90 else "",
            len(expected), len(available), source, "native_model", "observed",
            "partial" if partial else "available", "fixture", "qualified" if benchmark else "descriptive",
            reason=excluded.get(entity, ""), observed_subtotal=numerator,
            source_counts=((source, len(available)),), methodology_version=model,
        )))
    reason = ""
    if len(models) > 1:
        reason = "incompatible source-model tuples in requested scope"
    elif query.output == "partial":
        reason = "" if covered else "no eligible observations in scope"
    elif missing:
        reason = "no eligible observations in one or more applicable periods"
    elif query.output == "leaderboard" and len(results) < 20:
        reason = "fewer than 20 qualified peers"
    elif query.output == "average" and len(results) < 10:
        reason = "fewer than 10 qualified peers"
    elif excluded and query.output in {"comparison", "trend"}:
        reason = "required entity or point has incomplete support"
    elif not results:
        reason = "no eligible observations in scope"
    return ModelEvaluation(source, model, missing, tuple(excluded.items()), not reason, reason), points, tuple(results)


def resolve_expected(snapshot, query):
    evaluations = []
    dependencies = set()
    points = ()
    reference_points = ()
    fields = ("xg", "xa") if query.metric == "xgi" else (query.metric,)
    support = set(query.support)
    if query.reference:
        support.update(query.reference.support)
    for source in ((query.pinned_source,) if query.pinned_source else (U, BZZ)):
        models = {row.model for unit in support for field in fields
                  for row in snapshot.observations(unit, field)
                  if row.source == source and row.model and row.method == "native_expected" and _usable(row)}
        evaluation, points, values = _evaluate(snapshot, query, source, models)
        reference_values = ()
        if query.reference:
            reference = replace(query.reference, output=query.output)
            reference_eval, reference_points, reference_values = _evaluate(snapshot, reference, source, models)
            if query.output != "partial" and not reference_eval.accepted:
                evaluation = replace(evaluation, accepted=False, reason=evaluation.reason or
                                     f"reference: {reference_eval.reason}")
            evaluation = replace(evaluation, reference_missing_periods=reference_eval.missing_periods,
                                 reference_excluded=reference_eval.excluded)
        evaluations.append(evaluation)
        dependencies.update(revision for point in (*points, *reference_points) for revision in point.dependencies)
        if evaluation.accepted or query.pinned_source:
            return ExpectedResult(snapshot.revision, source, evaluation.model, values,
                                  points, tuple(evaluations), tuple(sorted(dependencies)),
                                  reference_values, reference_points)
    return ExpectedResult(snapshot.revision, "", "", (), points, tuple(evaluations),
                          tuple(sorted(dependencies)), (), reference_points)
