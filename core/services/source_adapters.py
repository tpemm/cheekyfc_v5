"""Versioned adapters for the retained DS evidence, without acquisition or writes."""
from hashlib import sha256
import json
from pathlib import Path

from analytics.players.metric_contracts import finite
from core.services.source_resolver import (
    AWARDS, BZZ, FTX, U, WHO, Observation, ResolverPolicy, ResolverSnapshot, State, Unit,
)

ADAPTER_VERSION = "ds-retained-v1"
OFFICIAL = "ds2a_validation/reference_population.json"
EXPECTED = "ds2e_validation/players.json"
FORMATIONS = "ds2e_validation/formations.json"
MANIFEST = "ds2e_validation/input_manifest.json"
EXPECTED_MODEL = {U: "understat-native-version-unknown", BZZ: "bzzoiro-native-version-unknown"}
MINUTE_METHOD = {U: "understat-native-integer", BZZ: "bzzoiro-native-displayed"}


def _artifact(root, relative):
    path = root / ".test_artifacts" / relative
    payload = path.read_bytes()
    return json.loads(payload), sha256(payload).hexdigest()


def _state(value):
    if value is None:
        return State.MISSING
    return State.ZERO if value == 0 else State.OBSERVED


def official_observations(rows, revision):
    """Retain official native periods. DS.2A alone cannot certify fixture scores."""
    for row in rows:
        unit = Unit(row["season"], row["player_id"], row["period"])
        score = finite(row.get("current_authoritative_score"))
        anchor_revision = f"{revision}:{row['native_unit_key']}"
        overlay = row["current_anchor_authority"] == "FANTRAX_VERIFIED_LIVE_SCORING"
        common = dict(unit=unit, source=FTX, mapping_revision=revision,
                      eligible_identity=True, anchor_revision=anchor_revision,
                      adapter_version=ADAPTER_VERSION)
        original = finite(row.get("original_csv_score"))
        if overlay:
            yield Observation(metric="fantasy_points", method="official_export", value=original,
                              state=_state(original), raw_revision=revision, complete=original is not None,
                              provenance=row.get("csv_source") or OFFICIAL, **{
                                  **common, "anchor_revision": f"{anchor_revision}:original",
                              })
        elif row["current_anchor_authority"] != "FANTRAX_DETAILED_CSV":
            continue
        yield Observation(metric="fantasy_points",
                          method="accepted_active_overlay" if overlay else "official_export",
                          value=score, state=_state(score), raw_revision=revision,
                          complete=score is not None,
                          evidence=frozenset({"reconciled_active"}) if overlay else frozenset(),
                          provenance=OFFICIAL, **common)
        ledger = row.get("official_ledger") or {}
        awards = ledger.get("awards") or {}
        coherent = (
            row.get("disposition") == "authoritative_revision_coherent_official_component_reference"
            and ledger.get("all_awards_reconcile") and ledger.get("returns_complete")
            and str(ledger.get("player_id")) == unit.entity and ledger.get("period") == unit.period
            and score is not None and finite(ledger.get("anchor")) == score
            and ledger.get("sha256") and all(finite(awards.get(code)) is not None for code in ("G", "AT", "CS"))
        )
        if coherent:
            for metric, code in zip(AWARDS, ("G", "AT", "CS")):
                value = finite(awards[code])
                yield Observation(metric=metric, method="coherent_ledger", value=value,
                                  state=_state(value), raw_revision=ledger["sha256"], complete=True,
                                  provenance=ledger.get("source") or OFFICIAL,
                                  observed_at=ledger.get("acquired_at") or "", **common)
        elif row.get("disposition") == "conflicting_observation":
            yield Observation(metric="goal_award", method="coherent_ledger", value=None,
                              state=State.CONFLICT, raw_revision=ledger.get("sha256") or revision,
                              provenance=ledger.get("source") or OFFICIAL, **common)


def expected_observations(rows, revision, manifest):
    for row in rows:
        source = row["provider"]
        if source not in EXPECTED_MODEL or not all(row.get(field) for field in
                                                  ("player_id", "fixture", "club", "period")):
            continue
        unit = Unit("2627", row["player_id"], row["period"], row["fixture"])
        path = row.get("source") or EXPECTED
        raw_revision = manifest.get(path, revision)
        for metric in ("xg", "xa"):
            value = finite(row.get(metric))
            state = State.INCOMPLETE if source == BZZ and metric == "xg" and value == 0 else _state(value)
            yield Observation(
                unit, metric, source, "native_expected", value, state, raw_revision, revision,
                eligible_identity=True, complete=state in {State.OBSERVED, State.ZERO}, model=EXPECTED_MODEL[source],
                minutes=finite(row.get("minutes")), minute_method=MINUTE_METHOD[source],
                provenance=path, adapter_version=ADAPTER_VERSION,
            )


def formation_observations(rows, revision):
    for row in rows:
        if row["provider"] not in {WHO, BZZ} or not all(row.get(key) for key in ("club", "fixture")):
            continue
        raw = str(row.get("formation") or "")
        shape = raw.replace("-", "").replace(" ", "")
        valid = (shape.isascii() and shape.isdecimal() and sum(map(int, shape)) == 10
                 and (row["starters"], row["unique_starters"], row["goalkeepers"]) == (11, 11, 1))
        # Formation evidence is fixture-only. Period 0 designates no period attribution.
        yield Observation(
            Unit("2627", row["club"], 0, row["fixture"], "club"), "starting_formation",
            row["provider"], "native_formation", "-".join(shape) if valid else raw or None,
            State.OBSERVED if valid else State.INCOMPLETE, revision, revision,
            eligible_identity=True, complete=valid, evidence=frozenset({"valid_xi"}) if valid else frozenset(),
            provenance=FORMATIONS, adapter_version=ADAPTER_VERSION,
        )


def retained_snapshot(root, *, policy=ResolverPolicy(), additional=()):
    """Build a pinned snapshot from accepted research products and optional staged observations."""
    root = Path(root)
    official, official_revision = _artifact(root, OFFICIAL)
    expected, expected_revision = _artifact(root, EXPECTED)
    formations, formation_revision = _artifact(root, FORMATIONS)
    manifest, _ = _artifact(root, MANIFEST)
    return ResolverSnapshot((
        *official_observations(official, official_revision),
        *expected_observations(expected, expected_revision, {row["path"]: row["sha256"] for row in manifest}),
        *formation_observations(formations, formation_revision),
        *additional,
    ), policy=policy)
