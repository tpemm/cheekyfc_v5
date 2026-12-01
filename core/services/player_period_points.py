"""Conservative current-season Player Research period-points integration."""
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

import pandas as pd

from analytics.players.metric_contracts import finite
from core.services.source_adapters import OFFICIAL, official_observations
from core.services.source_resolver import FTX, ResolverSnapshot, Unit


_INPUTS = (OFFICIAL, "ds2a_validation/input_manifest.json", "ds2a_validation/execution_final.json")
_WEEKLY = "data\\models\\season_2627\\current_player_weekly_2627.csv"
_METHODS = {
    "FANTRAX_DETAILED_CSV": "official_export",
    "FANTRAX_VERIFIED_LIVE_SCORING": "accepted_active_overlay",
}


def period_points_paths(root):
    return tuple(Path(root) / ".test_artifacts" / name for name in _INPUTS)


def period_points_signature(root):
    entries = []
    for path in period_points_paths(root):
        try:
            stat = path.stat()
            entries.append((str(path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            entries.append((str(path), None, None))
    return tuple(entries)


@lru_cache(maxsize=4)
def _retained_points(signature):
    if any(stamp is None for _, stamp, _ in signature):
        return None, None, "retained scoring evidence unavailable"
    try:
        reference, inputs, execution = (Path(path).read_bytes() for path, _, _ in signature)
        recorded_hashes = json.loads(execution)["created_file_sha256"]
        for name, payload in zip(_INPUTS[:2], (reference, inputs)):
            key = ".test_artifacts\\" + name.replace("/", "\\")
            if sha256(payload).hexdigest() != recorded_hashes[key]:
                return None, None, "retained scoring evidence does not match its recorded revision"
        weekly_revision = json.loads(inputs)[_WEEKLY]["sha256"]
        reference_revision = sha256(reference).hexdigest()
        observations = official_observations(json.loads(reference), reference_revision)
        return ResolverSnapshot(observations), weekly_revision, ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, None, "retained scoring evidence could not be verified"


def resolve_period_points(root, facts, player_id, cutoff, scoring):
    """Enrich existing period records with selected points and review decisions."""
    source, revision, evidence_issue = _retained_points(period_points_signature(root))
    weekly = facts.weekly
    rows = weekly.loc[weekly.fantrax_player_id.astype(str).str.strip("*").eq(player_id)]
    existing_rows = {int(row.period): row for row in rows.itertuples(index=False)}
    snapshot_revision = weekly.attrs.get("scoring_revision")
    as_of = pd.to_datetime(cutoff, utc=True)
    decisions = []
    for period in scoring["periods"]:
        gameweek = period["gameweek"]
        existing = period["official_total"]
        result = source.resolve(Unit(facts.season, player_id, gameweek), "fantasy_points") if source else None
        selected = result.selected if result else None
        if existing is None and not (result and result.candidates):
            continue
        status, reason = "existing", ""
        if evidence_issue:
            reason = evidence_issue
        elif not result.candidates:
            reason = "uncovered player-period"
        elif not selected:
            reason = result.reason or "resolver authority unresolved"
        elif snapshot_revision != revision:
            reason = "scoring revision mismatch"
        else:
            row = existing_rows.get(gameweek)
            authority = getattr(row, "fantasy_points_authority", None)
            built = pd.to_datetime(getattr(row, "build_timestamp", None), utc=True, errors="coerce")
            retrieved = pd.to_datetime(getattr(row, "source_retrieved_at", None), utc=True, errors="coerce")
            if selected.source != FTX or _METHODS.get(authority) != selected.method:
                reason = "Fantrax authority mismatch"
            elif pd.isna(built) or pd.isna(retrieved) or built > as_of or retrieved > as_of:
                reason = "scoring freshness unresolved at requested cutoff"
            elif existing != finite(selected.value):
                reason = "official point disagreement"
            else:
                status = "resolver"
                value = finite(selected.value)
                period["official_total"] = period["net_total"] = value
                if period["total_only_value"] is not None:
                    period["total_only_value"] = value
        decisions.append(dict(gameweek=gameweek, source=status, reason=reason,
                              existing_points=existing, resolver_points=selected.value if selected else None,
                              resolver_method=selected.method if selected else None,
                              resolver_state=result.state.value if result else None))
    scoring["official_points_resolution"] = dict(
        periods=decisions, scoring_revision=snapshot_revision, resolver_scoring_revision=revision,
        resolver_revision=source.revision if source else None,
        discrepancies=[row for row in decisions if row["reason"] and row["reason"] != "uncovered player-period"],
    )
    return scoring
