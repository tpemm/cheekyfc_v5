from datetime import datetime, timedelta, timezone

from fantrax.live.scoring_lifecycle import ScoringSnapshot, scoring_decision, scoring_revision


FINISH = datetime(2026, 12, 3, 21, 51, tzinfo=timezone.utc)
FIRST = ScoringSnapshot(FINISH + timedelta(minutes=8), "first", True)
DUE = FINISH + timedelta(hours=24)


def test_initial_and_delayed_finalization():
    def decision(now, **kwargs):
        return scoring_decision(now=now, finished_at=FINISH, **kwargs)

    assert decision(FINISH, period_closed=False).action == "acquire_provisional"
    assert decision(FIRST.observed_at, period_closed=False, observed=FIRST).action == "publish_provisional"
    assert decision(DUE - timedelta(seconds=1), period_closed=True, provisional=FIRST).due_at == DUE
    assert decision(DUE, period_closed=True, provisional=FIRST, observed=FIRST).action == "acquire_correction"
    revised = ScoringSnapshot(DUE, "revised", True)
    assert decision(DUE, period_closed=False, provisional=FIRST, observed=revised).action == "keep_provisional"
    result = decision(DUE, period_closed=True, provisional=FIRST, observed=revised)
    assert result.action == "finalize" and result.changed


def test_late_change_for_review_and_idempotent_receipt():
    final = ScoringSnapshot(DUE, "final", True)
    due = DUE + timedelta(days=7)
    def decision(now, **kwargs):
        return scoring_decision(now=now, finished_at=FINISH, period_closed=True, finalized=final, **kwargs)
    assert decision(due - timedelta(seconds=1)).action == "wait_late_check"
    assert decision(due).action == "acquire_late_check"
    assert decision(due, observed=ScoringSnapshot(due, "changed", True)).action == "review_late_change"
    assert decision(due, observed=ScoringSnapshot(due, "final", True)).action == "record_late_check"
    assert decision(due, late_checked=True).action == "complete"


def test_revision_detects_player_changes_with_equal_manager_totals():
    matchups = [("fixture", 119, 100)]
    first = [("manager", "player-a", "ACTIVE", 50), ("manager", "player-b", "ACTIVE", 69)]
    changed = [("manager", "player-a", "ACTIVE", 51), ("manager", "player-b", "ACTIVE", 68)]
    assert scoring_revision(matchups, first) == scoring_revision(matchups, reversed(first))
    assert scoring_revision(matchups, first) != scoring_revision(matchups, changed)
