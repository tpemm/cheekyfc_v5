"""Read-only DS.5 coverage and freshness evidence for Player Research Trends."""
from collections import Counter

import pandas as pd

from core.services.player_period_points import _METHODS, _retained_points, period_points_signature
from core.services.source_resolver import AWARDS, State, Unit


def _time(value):
    stamp = pd.to_datetime(value, utc=True, errors="coerce")
    return None if pd.isna(stamp) else stamp


def _summary(metric, context, covered, eligible, signals, *, cutoff=None, last_period=None,
             known_opportunities=None, source=None, observations=None):
    if eligible is None:
        coverage = "unknown"
    elif eligible == 0:
        coverage = "not_applicable"
    elif covered == eligible:
        coverage = "complete"
    else:
        coverage = "partial" if covered else "missing"
    return dict(metric=metric, source=source, requested_window=context["scope_label"],
                requested_periods=context["requested_periods"], eligible_observations=eligible,
                covered_observations=covered, known_opportunities=known_opportunities,
                coverage=coverage, signals=dict(signals), last_verified_period=last_period,
                last_verified_data_cutoff=cutoff.isoformat() if cutoff is not None else None,
                freshness=("stale_evidence_present" if signals.get("stale_evidence") else
                           "verified_cutoff_known" if cutoff is not None else "unknown"),
                observations=observations or [])


def _official_rows(facts, pid, scoring, cutoff):
    current = facts.season == "2627"
    weekly = facts.weekly[facts.weekly.fantrax_player_id.astype(str).str.strip("*").eq(pid)]
    weekly_rows = {int(row.period): row for row in weekly.itertuples(index=False)}
    decisions = {row["gameweek"]: row for row in scoring.get("official_points_resolution", {}).get("periods", ())}
    acquired = set(scoring["context"]["acquired_periods"])
    observations = []
    for period in scoring["periods"]:
        gw = period["gameweek"]
        row = weekly_rows.get(gw)
        decision = decisions.get(gw, {})
        reason = decision.get("reason", "")
        retrieved = _time(getattr(row, "source_retrieved_at", None))
        built = _time(getattr(row, "build_timestamp", None))
        flags = []
        if reason in {"official point disagreement", "Fantrax authority mismatch"} or decision.get(
            "resolver_state"
        ) == State.CONFLICT.value:
            flags.append("scoring_conflict")
        if reason == "scoring revision mismatch" or any(
            stamp is not None and stamp > cutoff for stamp in (retrieved, built)
        ):
            flags.append("stale_evidence")
        if period["official_total"] is None:
            state = "missing"
        elif not current:
            state = "frozen_official"
        elif gw not in acquired or getattr(row, "fantasy_points_authority", None) not in _METHODS:
            state = "unknown_authority"
        else:
            state = "official"
        verified = (retrieved if state == "official" and retrieved is not None and built is not None
                    and retrieved <= cutoff and built <= cutoff and "scoring_conflict" not in flags else None)
        observations.append(dict(gameweek=gw, state=state, points_available=period["official_total"] is not None,
                                 flags=flags, reason=reason, cutoff=verified))
    return observations


def _ghost_rows(root, facts, pid, scoring, official, cutoff):
    current = facts.season == "2627"
    reader, revision, evidence_issue = (_retained_points(period_points_signature(root)) if current
                                       else (None, None, "frozen season"))
    coherent_revision = bool(reader and revision and revision == facts.weekly.attrs.get("scoring_revision"))
    decisions = {row["gameweek"]: row for row in scoring.get("official_points_resolution", {}).get("periods", ())}
    result = []
    for period, points in zip(scoring["periods"], official):
        gw = period["gameweek"]
        decision = decisions.get(gw, {})
        evidence = reader.resolve(Unit(facts.season, pid, gw), "ghost_points") if reader else None
        state, reason, verified = "missing", evidence_issue, None
        if not current:
            state = "frozen" if period["frozen_ghost"] is not None else "missing"
        elif "scoring_conflict" in points["flags"] or (
            coherent_revision and evidence.state == State.CONFLICT
        ):
            state, reason = "scoring_conflict", "official scoring anchor or award ledger disagreement"
        elif reader is None:
            state = "missing_input"
        elif evidence.candidates and not coherent_revision:
            state, reason = "stale_evidence", "ledger reference is for a different weekly revision"
        elif "stale_evidence" in points["flags"]:
            state, reason = "stale_evidence", "official scoring evidence is outside the requested cutoff"
        elif evidence and evidence.selected and decision.get("source") == "resolver":
            stamps = [_time(candidate.observation.observed_at) for candidate in evidence.candidates
                      if candidate.disposition == "selected" and candidate.observation.metric in AWARDS]
            if any(stamp is not None and stamp > cutoff for stamp in stamps):
                state, reason = "stale_evidence", "award ledger was acquired after the requested cutoff"
            else:
                state, reason = "ledger_backed", ""
                if len(stamps) == len(AWARDS) and all(stamp is not None for stamp in stamps):
                    verified = max(stamps)
        elif evidence and evidence.selected:
            state, reason = "unknown_authority", decision.get("reason") or "compatible score revision not verified"
        elif evidence:
            reason = evidence.reason
        result.append(dict(gameweek=gw, state=state, reason=reason, cutoff=verified,
                           displayed_quality=period["ghost_quality"],
                           estimate_available=period["estimated_ghost"] is not None))
    return result


def _period_summary(metric, context, rows, covered_states, source):
    covered = [row for row in rows if row["state"] in covered_states]
    stamps = [row["cutoff"] for row in covered if row["cutoff"] is not None]
    signals = Counter(row["state"] for row in rows)
    signals.update(flag for row in rows for flag in row.get("flags", ()))
    if metric == "ghost":
        signals["estimates_available"] = sum(row["estimate_available"] for row in rows)
    # These trends scopes do not supply authoritative membership intervals. The
    # requested calendar count is useful context but is not an eligibility denominator.
    return _summary(metric, context, len(covered), None, signals, source=source,
                    cutoff=max(stamps, default=None),
                    last_period=max((row["gameweek"] for row in covered if row["cutoff"] is not None), default=None),
                    observations=[{**row, "cutoff": row["cutoff"].isoformat() if row["cutoff"] is not None else None}
                                  for row in rows])


def trends_data_quality(root, facts, pid, as_of, records):
    """Describe evidence without replacing any scoring, Ghost, or supplemental value."""
    cutoff = _time(as_of)
    scoring = records["scoring_periods"]
    official = _official_rows(facts, pid, scoring, cutoff)
    ghost = _ghost_rows(root, facts, pid, scoring, official, cutoff)
    context = scoring["context"]
    metrics = [_period_summary("official_points", context, official, {"official", "frozen_official"}, "Fantrax"),
               _period_summary("ghost", context, ghost, {"ledger_backed", "frozen"}, "Fantrax award ledger"
                               if facts.season == "2627" else "frozen historical snapshot")]
    underlying = records["underlying_comparison"]
    for metric in underlying["metrics"]:
        if metric["metric"] not in {"xg", "xa", "xgi"}:
            continue
        for basis, metric_context in (("recent", underlying["context"]), ("season", underlying["season_context"])):
            evidence = metric[basis]
            known = evidence["expected_observations"]
            covered = evidence["observed_observations"]
            eligible = known if (metric_context["eligibility_authority"] == "verified"
                                 and metric_context["participation_complete"]) else None
            signals = {"observed": covered, "missing_on_known_appearances": known - covered}
            if covered and evidence.get("exactness") == "estimated":
                signals["estimated_denominator"] = 1
            if facts.provider.attrs.get("input_present") is False:
                signals["missing_input"] = 1
            metrics.append(_summary(metric["metric"], metric_context, covered, eligible, signals,
                                    known_opportunities=known, source=metric["provider"]))
    conflicts = [dict(gameweek=row["gameweek"], metric="official_points", reason=row["reason"])
                 for row in official if "scoring_conflict" in row["flags"]]
    conflicts.extend(dict(gameweek=row["gameweek"], metric="ghost", reason=row["reason"])
                     for row in ghost if row["state"] == "scoring_conflict")
    inputs = {
        "provider_player_match": facts.provider.attrs.get("input_present"),
        "supplemental_player_match": facts.log.attrs.get("supplemental_input_present"),
    }
    return dict(metrics=metrics, scoring_conflicts=conflicts,
                supplemental_inputs={name: "unknown" if present is None else "present" if present else "missing"
                                     for name, present in inputs.items()})
