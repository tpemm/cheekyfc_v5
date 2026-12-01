"""Deterministic player research windows; no acquisition or presentation imports."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json

import pandas as pd


def truth(value):
    return pd.notna(value) and str(value).lower() in {"true", "1", "1.0"}


@dataclass(frozen=True)
class WindowSpec:
    kind: str = "season"
    n: int | None = None
    period: int | None = None
    match_id: str | None = None

    def __post_init__(self):
        if self.kind not in {"season", "last_gws", "gw", "match", "appearances", "starts", "team_matches"}:
            raise ValueError("Unsupported window kind")
        if self.kind in {"last_gws", "appearances", "starts", "team_matches"} and (self.n is None or self.n < 1):
            raise ValueError("Window N must be positive")
        if self.kind == "gw" and self.period is None:
            raise ValueError("Individual GW requires a period")
        if self.kind == "match" and not self.match_id:
            raise ValueError("Individual match requires canonical match identity")

    @classmethod
    def from_label(cls, label):
        return cls() if label in {"Season", "Full Season"} else cls("last_gws", n=int(label.split()[1]))


@dataclass(frozen=True)
class WindowScope:
    season: str
    spec: WindowSpec
    periods: tuple[int, ...]
    match_ids: tuple[str, ...]
    label: str
    scope_id: str
    eligibility_status: str = "not_required"
    reason: str = ""


def completed_periods(periods, status, as_of):
    """Explicit finalization wins independently of fixture flags or clock end."""
    if periods.period.duplicated().any():
        raise ValueError("Duplicate authoritative periods")
    stamp = pd.to_datetime(as_of, utc=True)
    finalized = set()
    if not status.empty:
        if status.period.duplicated().any():
            raise ValueError("Duplicate period status")
        mask=status.finalized.map(truth)
        if "retrieved_at" in status:
            known_at=pd.to_datetime(status.retrieved_at,utc=True,errors="coerce")
            mask &= known_at.isna() | known_at.le(stamp)
        finalized = set(status.loc[mask, "period"].astype(int))
    ends = pd.to_datetime(periods.period_end, utc=True)
    return tuple(sorted(set(periods.loc[ends.le(stamp), "period"].astype(int)) | finalized))


def eligible_team_fixtures(fixtures, observations, eligibility=None):
    """A missing membership interval yields an explicit observed-club envelope."""
    if fixtures.empty:
        return fixtures.copy(), "unavailable"
    if eligibility is not None and not eligibility.empty:
        masks = []
        dates = pd.to_datetime(fixtures.kickoff_time, utc=True)
        for row in eligibility.to_dict("records"):
            start = pd.to_datetime(row["eligible_from"], utc=True)
            end = pd.to_datetime(row.get("eligible_to"), utc=True) if pd.notna(row.get("eligible_to")) else pd.Timestamp.max.tz_localize("UTC")
            masks.append((fixtures.home_club_id.eq(row["club_id"]) | fixtures.away_club_id.eq(row["club_id"])) & dates.between(start, end))
        mask = pd.concat(masks, axis=1).any(axis=1)
        return fixtures[mask].copy(), "verified_intervals"
    if observations.empty or "club_id" not in observations:
        return fixtures.iloc[:0].copy(), "unverified_membership"
    clubs = set(observations.club_id.dropna())
    first = pd.to_datetime(observations.date, utc=True).min()
    mask = (fixtures.home_club_id.isin(clubs) | fixtures.away_club_id.isin(clubs)) & pd.to_datetime(fixtures.kickoff_time, utc=True).ge(first)
    return fixtures[mask].copy(), "observed_club_envelope_only"


def resolve_window(season, spec, periods, period_status, fixtures, observations, *, as_of, eligibility=None, completed_match_ids=None):
    accepted = completed_periods(periods, period_status, as_of)
    selected_periods = accepted
    reason = ""
    if spec.kind == "last_gws": selected_periods = accepted[-spec.n:]
    elif spec.kind == "gw": selected_periods = (spec.period,) if spec.period in accepted else ()
    eligible = fixtures[fixtures.fantrax_period.isin(selected_periods)].copy()
    if not eligible.empty:
        eligible = eligible[pd.to_datetime(eligible.kickoff_time, utc=True).le(pd.to_datetime(as_of, utc=True))]
        proven=set(completed_match_ids) if completed_match_ids is not None else set(observations.get("canonical_match_id",pd.Series(dtype=str)))
        complete=eligible.get("completed",pd.Series(False,index=eligible.index)).map(truth)|eligible.match_id.isin(proven)
        eligible=eligible[complete]
        eligible = eligible.sort_values(["kickoff_time", "match_id"])
    membership = "not_required"
    if spec.kind == "team_matches":
        eligible, membership = eligible_team_fixtures(eligible, observations, eligibility)
        eligible = eligible.tail(spec.n)
    elif spec.kind in {"appearances", "starts"}:
        field = "started" if spec.kind == "starts" else "appeared"
        observed = observations[observations.get(field, pd.Series(False, index=observations.index)).map(truth)]
        observed = observed[observed.canonical_match_id.isin(eligible.match_id)]
        ids = observed.sort_values(["date", "canonical_match_id"]).canonical_match_id.drop_duplicates().tail(spec.n)
        eligible = eligible[eligible.match_id.isin(ids)]
    elif spec.kind == "match":
        eligible = eligible[eligible.match_id.eq(spec.match_id)]
    if spec.kind not in {"season", "last_gws", "gw"}:
        selected_periods = tuple(int(value) for value in sorted(eligible.fantrax_period.dropna().astype(int).unique()))
    ids = tuple(eligible.match_id.astype(str))
    if not selected_periods: reason = "No completed or accepted-final periods in requested scope"
    label = {"season": "Full Season", "last_gws": f"Last {spec.n} Fantrax GWs", "gw": f"Fantrax GW {spec.period}",
             "match": f"Match {spec.match_id}", "appearances": f"Last {spec.n} appearances",
             "starts": f"Last {spec.n} starts", "team_matches": f"Last {spec.n} eligible team matches"}[spec.kind]
    payload = {"season": str(season), "window": asdict(spec), "periods": selected_periods,
               "matches": ids, "membership": membership}
    scope_id = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]
    return WindowScope(str(season), spec, tuple(selected_periods), ids, label, scope_id, membership, reason)
