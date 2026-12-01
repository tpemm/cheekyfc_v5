"""Framework-free player metric types. Missingness and sample size are independent."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
import math

METHODOLOGY_VERSION = "player-metrics-v1"


class MetricKind(str, Enum):
    COUNT = "count"
    TOTAL = "total"
    RATE = "rate"
    PERCENTAGE = "percentage"
    RATIO = "ratio"
    RATING = "rating"
    RANK = "rank"


@dataclass(frozen=True)
class MetricDefinition:
    identifier: str
    kind: MetricKind
    semantic_version: str = "1"
    default_basis: str = "Total"


FIXED_METRICS = {
    "xg_per_shot": MetricKind.RATIO, "sot_rate": MetricKind.PERCENTAGE,
    "pass_completion_pct": MetricKind.PERCENTAGE, "cross_success_pct": MetricKind.PERCENTAGE,
    "dribble_success_pct": MetricKind.PERCENTAGE, "aerial_win_pct": MetricKind.PERCENTAGE,
    "rating": MetricKind.RATING, "set_piece_rank": MetricKind.RANK,
}
COUNT_METRICS = ("goals", "assists", "clean_sheets", "key_passes", "shots", "shots_on_target",
    "successful_dribbles", "dribbles_attempted", "tackles", "tackles_won", "interceptions",
    "clearances", "recoveries", "blocked_passes", "blocks", "aerial_attempts", "aerial_wins",
    "passes_attempted", "passes_completed", "through_balls", "cross_attempts", "accurate_crosses",
    "dispossessions", "yellow_cards", "red_cards", "saves", "penalties_saved")
DEFINITIONS = {name: MetricDefinition(name, MetricKind.COUNT, default_basis="Per 90") for name in COUNT_METRICS}
DEFINITIONS.update({name: MetricDefinition(name, kind) for name, kind in FIXED_METRICS.items()})
DEFINITIONS.update({name: MetricDefinition(name, MetricKind.TOTAL, default_basis="Per 90")
                    for name in ("xg", "xa", "xgi", "xgot")})
DEFINITIONS.update({name: MetricDefinition(name,MetricKind.TOTAL,default_basis="Per Start") for name in ("fantasy_points","ghost_points")})
DEFINITIONS.update({name: MetricDefinition(name,MetricKind.COUNT) for name in ("appearances","starts","substitute_appearances","minutes")})
DEFINITIONS["minutes_per_substitute_appearance"]=MetricDefinition("minutes_per_substitute_appearance",MetricKind.RATE,default_basis="Natural")


def finite(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class MetricResult:
    metric_id: str
    season: str
    scope_id: str
    value: float | None
    numerator: float | None
    denominator: float | None
    denominator_unit: str
    expected_observations: int
    observed_observations: int
    source: str
    authority_tier: str
    exactness: str
    status: str
    attribution_quality: str
    sample_eligibility: str
    reason: str = ""
    observed_subtotal: float | None = None
    source_counts: tuple[tuple[str, int], ...] = ()
    semantic_version: str = "1"
    methodology_version: str = METHODOLOGY_VERSION

    def to_dict(self):
        return asdict(self)


def transform_value(value, field, basis, *, starts=None, minutes=None):
    """Compatibility transform; fixed ratios/percentages/ratings/ranks never scale."""
    value = finite(value)
    if field in FIXED_METRICS or basis == "Total":
        return value
    denominator = finite(starts if basis == "Per Start" else minutes)
    if value is None or denominator is None or denominator <= 0:
        return None
    return value / denominator * (90 if basis == "Per 90" else 1)
