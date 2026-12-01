"""Explicit authoritative membership proof; appearances never invent registration."""
from dataclasses import dataclass
import pandas as pd
from analytics.players.windows import truth,eligible_team_fixtures


@dataclass(frozen=True)
class EligibilityScope:
    authority: str
    periods: tuple[int,...] | None
    match_ids: tuple[str,...] | None
    intervals: tuple
    source: str
    reason: str

    def frame(self):
        return pd.DataFrame(self.intervals,columns=["club_id","eligible_from","eligible_to","source"])


def resolve_eligibility(scope,periods,fixtures,observations,intervals=None,*,schedule_complete=False):
    """Verify only supplied, explicitly sourced membership plus schedule coverage.

    A caller must supply authoritative intervals. Current acquisition does not
    collect these consistently; no fallback is promoted to verified authority.
    """
    fallback=EligibilityScope("qualified" if not observations.empty else "unavailable",None,None,(),"observed participation",
        "Authoritative membership intervals unavailable")
    if intervals is None or intervals.empty:return fallback
    required={"club_id","eligible_from","eligible_to","source","verified"}
    if not required.issubset(intervals):return fallback
    data=intervals.copy()
    trusted=data.source.fillna("").astype(str).str.upper().str.startswith(("FANTRAX","VERIFIED_CLUB_REGISTRATION"))
    if not data.verified.map(truth).all() or not trusted.all():return fallback
    starts=pd.to_datetime(data.eligible_from,utc=True,errors="coerce")
    ends=pd.to_datetime(data.eligible_to,utc=True,errors="coerce")
    if starts.isna().any() or (data.eligible_to.notna()&ends.isna()).any() or (ends.notna()&ends.lt(starts)).any():
        raise ValueError("Invalid authoritative membership interval")
    data["eligible_from"]=starts
    data["eligible_to"]=ends
    # Overlapping registrations at different clubs would make opportunity
    # attribution ambiguous. Adjacent transfers must have distinct boundaries.
    for i,row in data.reset_index(drop=True).iterrows():
        end=row.eligible_to if pd.notna(row.eligible_to) else pd.Timestamp.max.tz_localize("UTC")
        for _,other in data.reset_index(drop=True).iloc[i+1:].iterrows():
            other_end=other.eligible_to if pd.notna(other.eligible_to) else pd.Timestamp.max.tz_localize("UTC")
            if row.eligible_from<=other_end and other.eligible_from<=end:raise ValueError("Overlapping authoritative membership intervals")
    if not schedule_complete or not {"period_start","period_end"}.issubset(periods):
        return EligibilityScope("qualified",None,None,(),", ".join(data.source.unique()),"Membership known but complete period/schedule evidence unavailable")
    selected=periods[periods.period.isin(scope.periods)]
    mask=pd.Series(False,index=selected.index)
    for row in data.itertuples():
        end=row.eligible_to if pd.notna(row.eligible_to) else pd.Timestamp.max.tz_localize("UTC")
        mask|=pd.to_datetime(selected.period_start,utc=True).le(end)&pd.to_datetime(selected.period_end,utc=True).ge(row.eligible_from)
    eligible_periods=tuple(selected.loc[mask,"period"].astype(int))
    team,_=eligible_team_fixtures(fixtures[fixtures.match_id.isin(scope.match_ids)],observations,data)
    # Observed appearances contradicting membership are a source conflict, not
    # permission to modify the interval or silently assign another club.
    canonical=fixtures.set_index("match_id")
    for row in observations[observations.canonical_match_id.isin(scope.match_ids)].itertuples():
        if not truth(getattr(row,"appeared",False)):continue
        if row.canonical_match_id not in canonical.index:raise ValueError("Canonical fixture unavailable for membership validation")
        fixture=canonical.loc[row.canonical_match_id]
        if row.club_id not in (fixture.home_club_id,fixture.away_club_id):raise ValueError("Appearance club contradicts canonical fixture")
        date=pd.to_datetime(fixture.kickoff_time,utc=True)
        own=data[data.club_id.eq(row.club_id)]
        if not any(date>=r.eligible_from and (pd.isna(r.eligible_to) or date<=r.eligible_to) for r in own.itertuples()):
            raise ValueError("Observed appearance contradicts authoritative membership")
    tuples=tuple(data[["club_id","eligible_from","eligible_to","source"]].itertuples(index=False,name=None))
    return EligibilityScope("verified",eligible_periods,tuple(team.match_id.astype(str)),tuples,", ".join(sorted(data.source.unique())),"")
