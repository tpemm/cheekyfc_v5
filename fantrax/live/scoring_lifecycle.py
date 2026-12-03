"""Decide official scoring transitions independently of supplemental products."""

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class ScoringSnapshot:
    observed_at: datetime
    revision: str
    reconciled: bool


@dataclass(frozen=True)
class ScoringDecision:
    action: str
    due_at: datetime | None = None
    changed: bool = False


def scoring_decision(*, now, finished_at, period_closed, observed=None,
                     provisional=None, finalized=None, late_checked=False):
    """Compare retained receipts. Record them only after the action succeeds."""
    if finalized is not None:
        if late_checked:
            return ScoringDecision("complete")
        due = finalized.observed_at + timedelta(days=7)
        if now < due:
            return ScoringDecision("wait_late_check", due)
        if observed is None or not due <= observed.observed_at <= now or not observed.reconciled:
            return ScoringDecision("acquire_late_check", due)
        changed = observed.revision != finalized.revision
        return ScoringDecision("review_late_change" if changed else "record_late_check", due, changed)

    if finished_at is None or finished_at > now:
        return ScoringDecision("wait_fixture_completion")
    if provisional is None:
        if observed is None or not finished_at <= observed.observed_at <= now or not observed.reconciled:
            return ScoringDecision("acquire_provisional")
        return ScoringDecision("publish_provisional")

    due = finished_at + timedelta(hours=24)
    if now < due:
        return ScoringDecision("wait_correction", due)
    if observed is None or not due <= observed.observed_at <= now or (
        observed.observed_at <= provisional.observed_at or not observed.reconciled
    ):
        return ScoringDecision("acquire_correction", due)
    changed = observed.revision != provisional.revision
    if not period_closed:
        return ScoringDecision("keep_provisional", due, changed)
    return ScoringDecision("finalize", due, changed)


def plan_from_receipt(receipt, now):
    """Use a persisted scoring receipt without changing any data."""
    def stamp(value):
        return datetime.fromisoformat(value) if value else None

    def snapshot(key):
        entry = receipt.get(key)
        if entry is None:
            return None
        return ScoringSnapshot(stamp(entry["observed_at"]), entry["revision"], entry["reconciled"] is True)

    return scoring_decision(
        now=now, finished_at=stamp(receipt.get("finished_at")),
        period_closed=receipt.get("period_closed") is True,
        observed=snapshot("observed"), provisional=snapshot("provisional"),
        finalized=snapshot("finalized"), late_checked=receipt.get("late_checked") is True,
    )
