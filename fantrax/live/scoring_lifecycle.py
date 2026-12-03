"""Decide official scoring transitions independently of supplemental products."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json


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


def scoring_revision(matchup_scores, player_scores):
    """Hash stable score and lineup facts, independent of retrieval time or row order."""
    facts = [sorted(map(tuple, matchup_scores)), sorted(map(tuple, player_scores))]
    return hashlib.sha256(json.dumps(facts, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def observe_official_scores(raw_root, season, period):
    """Read the validated Fantrax caches without touching them or publishing."""
    import pandas as pd
    from core.services.refresh_execution import read_json
    from fantrax.live.matchup_acquisition import normalize_live_scoring, three_way_reconciliation
    from fantrax.live.weekly_acquisition import period_directory, valid_cached_period

    weekly = period_directory(raw_root, period)
    matchup = raw_root / "matchups" / f"period_{period:02d}"
    payload = (matchup / "live_scoring.json").read_bytes()
    metadata = read_json(matchup / "metadata.json")
    weekly_metadata = read_json(weekly / "metadata.json")
    if (not valid_cached_period(raw_root, period) or metadata.get("validation_status") != "valid"
        or hashlib.sha256(payload).hexdigest() != metadata.get("checksum")):
        raise ValueError("Fantrax scoring cache validation failed")
    matchups, players = normalize_live_scoring(
        json.loads(payload), season_id=season, period=period, acquired_at=metadata["acquired_at"])
    detailed = pd.read_csv(weekly / "weekly_player_stats.csv", low_memory=False).rename(
        columns={"manager_id": "current_manager_id"})
    managers, paired = three_way_reconciliation(matchups, players, detailed)
    reconciled = (len(matchups) == 6 and len(managers) == 12
                  and managers.fantrax_team_id.nunique() == 12
                  and not paired.duplicated(["fantrax_team_id", "fantrax_player_id"]).any()
                  and managers.diff_matchup_vs_live.abs().le(.01).all()
                  and paired.live_scoring_fpts.notna().equals(paired.csv_fpts.notna()))
    verified_rows = players[players.live_scoring_fpts.notna()]
    revision = scoring_revision(
        matchups[["matchup_id", "home_score", "away_score"]].itertuples(index=False, name=None),
        verified_rows[["fantrax_team_id", "fantrax_player_id", "lineup_status",
                       "live_scoring_fpts"]].itertuples(index=False, name=None),
    )
    observed_at = min(datetime.fromisoformat(metadata["acquired_at"]),
                      datetime.fromisoformat(weekly_metadata["retrieved_at"]))
    return ScoringSnapshot(observed_at, revision, bool(reconciled))
