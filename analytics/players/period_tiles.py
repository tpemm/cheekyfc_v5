"""Pure period-oriented recent scoring and upcoming schedule records. No I/O."""
import pandas as pd
from analytics.players.metric_contracts import finite
from analytics.players.windows import completed_periods,truth
from analytics.teams.schedule_sync import scoring_period,ACCEPTED


def complete_schedule(matches,club_ids):
    clubs=set(club_ids)
    if not clubs or matches.match_id.duplicated().any():return False
    pairs=set(zip(matches.home_club_id,matches.away_club_id))
    return len(matches)==len(clubs)*(len(clubs)-1) and pairs=={(a,b) for a in clubs for b in clubs if a!=b}


def current_club(player_id,identities,clubs):
    own=identities[identities.fantrax_player_id.astype(str).eq(str(player_id))]
    if len(own)!=1:return None,"Current identity unavailable or duplicated"
    row=own.iloc[0];valid=set(clubs.canonical_club_id)
    candidates=set()
    canonical=row.get("canonical_club_id")
    if pd.notna(canonical) and canonical in valid:candidates.add(canonical)
    value=row.get("premier_league_club")
    if pd.notna(value):
        for field in ("fantrax_code","canonical_club_id","canonical_name","abbreviation"):
            candidates.update(clubs.loc[clubs[field].astype(str).str.casefold().eq(str(value).casefold()),"canonical_club_id"])
    if len(candidates)!=1:return None,"Current club identity unresolved or conflicting"
    return next(iter(candidates)),"Current canonical/Fantrax club identity"


def period_tiles(player_id,weekly,observations,fixtures,periods,status,*,as_of,n=5,eligibility=None,
                 schedule_complete=False,requested_periods=None):
    if n not in {5,10}:raise ValueError("Recent horizon must be five or ten")
    accepted=completed_periods(periods,status,as_of)
    selected=tuple(requested_periods) if requested_periods is not None else accepted[-n:]
    if not set(selected)<=set(accepted):raise ValueError("Recent tiles require completed authoritative periods")
    selected=tuple(p for p in accepted if p in selected)
    own=weekly[weekly.fantrax_player_id.astype(str).str.strip("*").eq(str(player_id))]
    if own.period.duplicated().any():raise ValueError("Duplicate official player-period score")
    rows=own.set_index("period").to_dict("index")
    log=observations[observations.fantrax_player_id.astype(str).str.strip("*").eq(str(player_id))]
    output=[]
    for period in selected:
        row=rows.get(period,{});score=finite(row.get("fantasy_points"));apps=finite(row.get("appearance"))
        observed=log[log.fantrax_period.eq(period)]
        seen=observed.get("appeared",pd.Series(False,index=observed.index)).map(truth).any()
        if apps==0 and seen:raise ValueError("Official nonappearance conflicts with canonical appearance")
        appearance="confirmed_appearance" if (apps is not None and apps>0) or seen else "confirmed_nonappearance" if apps==0 else "unavailable"
        eligible="verified" if eligibility is not None and eligibility.authority=="verified" else "unverified"
        outside=eligible=="verified" and period not in eligibility.periods
        proven=fixtures[fixtures.match_id.isin(eligibility.match_ids)] if eligible=="verified" else fixtures[fixtures.match_id.isin(observed.canonical_match_id)]
        games=proven[proven.fantrax_period.eq(period)].drop_duplicates("match_id")
        opponent=[]
        for game in games.itertuples():
            if eligible=="verified":
                membership=eligibility.frame();kickoff=pd.to_datetime(game.kickoff_time,utc=True)
                starts=pd.to_datetime(membership.eligible_from,utc=True)
                ends=pd.to_datetime(membership.eligible_to,utc=True)
                sides=membership[starts.le(kickoff)&(ends.isna()|ends.ge(kickoff))].club_id
            else:sides=observed.club_id
            for club in sides.dropna().unique():
                if club==game.home_club_id:opponent.append({"match_id":game.match_id,"opponent_id":game.away_club_id,"home_away":"H"})
                elif club==game.away_club_id:opponent.append({"match_id":game.match_id,"opponent_id":game.home_club_id,"home_away":"A"})
        blank=eligible=="verified" and schedule_complete and games.empty and not outside
        fixture_state="blank" if blank else "observed_fixtures" if opponent else "unknown_acquisition"
        state="outside_eligibility" if outside else "blank" if blank else appearance if appearance!="unavailable" else "unavailable_acquisition"
        definition=periods.loc[periods.period.eq(period)].iloc[0]
        output.append({"gameweek":int(period),"score":score,"score_status":"official_observed" if score is not None else "unavailable",
            "appearance_status":appearance,"appearances":apps,"fixture_status":fixture_state,"eligibility_status":eligible,
            "status":state,"opponents":opponent,"source":"Fantrax player-period" if score is not None else "not_observed",
            "period_source":definition.get("source","frozen historical period mapping"),"period_start":definition.get("period_start"),
            "period_end":definition.get("period_end"),"reason":"Eligibility not proven" if eligible=="unverified" else ""})
    return output


def scoring_period_evidence(player_id,weekly,periods,status,scope,*,as_of):
    """Describe calendar/acquisition/finalization independently; never calculate a rate."""
    stamp=pd.to_datetime(as_of,utc=True)
    chronological=tuple(periods.loc[pd.to_datetime(periods.period_end,utc=True).le(stamp),'period'].astype(int))
    known=status.copy()
    if 'retrieved_at' in known:
        retrieved=pd.to_datetime(known.retrieved_at,utc=True,errors='coerce')
        known=known[retrieved.isna()|retrieved.le(stamp)]
    acquired=known.get('status',pd.Series('',index=known.index)).eq('ACQUIRED')
    if 'validation_status' in known:acquired &= known.validation_status.eq('valid')
    if 'row_count' in known:acquired &= pd.to_numeric(known.row_count,errors='coerce').gt(0)
    acquired_periods=tuple(known.loc[acquired,'period'].astype(int))
    finalized=tuple(known.loc[known.finalized.map(truth),'period'].astype(int))
    own=weekly[weekly.fantrax_player_id.astype(str).str.strip('*').eq(str(player_id))]
    if own.period.duplicated().any():raise ValueError('Duplicate official player-period score')
    observed=tuple(own.loc[pd.to_numeric(own.fantasy_points,errors='coerce').notna(),'period'].astype(int))
    selected=tuple(scope.periods)
    missing=tuple(p for p in selected if p not in observed)
    complete=tuple(p for p in selected if p in observed and p in acquired_periods)
    return dict(scope_id=scope.scope_id,scope_label=scope.label,selected_periods=selected,
                latest_chronological_completed=max(chronological,default=None),
                latest_accepted_completed=max(completed_periods(periods,status,stamp),default=None),
                latest_acquired=max(acquired_periods,default=None),latest_finalized=max(finalized,default=None),
                latest_complete_in_scope=max(complete,default=None),latest_player_observed=max((p for p in selected if p in observed),default=None),
                acquired_periods=acquired_periods,finalized_periods=finalized,
                observed_periods=tuple(p for p in selected if p in observed),missing_score_periods=missing,
                unacquired_periods=tuple(p for p in selected if p not in acquired_periods),
                pending_periods=tuple(p for p in missing if p not in acquired_periods),
                source='Fantrax period boundaries, acquisition/finalization status and official player-period scores')


def upcoming_tiles(club_id,matches,team_fixtures,periods,status,*,as_of,n=5,history=None,club_ids=(),completed_match_ids=()):
    if n not in {5,8,10}:raise ValueError("Fixture horizon must be five, eight or ten gameweeks")
    if "competition_type" in matches:matches=matches[matches.competition_type.eq("league")]
    accepted=set(completed_periods(periods,status,as_of))
    horizon=tuple(int(p) for p in periods.sort_values("period").period if p not in accepted)[:n]
    now=pd.to_datetime(as_of,utc=True)
    if matches.match_id.duplicated().any():raise ValueError("Duplicate canonical fixture")
    full=complete_schedule(matches,club_ids)
    known_club=club_id in set(club_ids)
    own=matches[(matches.home_club_id.eq(club_id)|matches.away_club_id.eq(club_id))].copy()
    difficulty=team_fixtures[team_fixtures.club_id.eq(club_id)] if not team_fixtures.empty else team_fixtures
    if not difficulty.empty and difficulty.match_id.duplicated().any():raise ValueError("Duplicate club fixture difficulty")
    strength=difficulty.set_index("match_id").to_dict("index") if not difficulty.empty else {}
    history=pd.DataFrame() if history is None else history
    items=[];unresolved=[]
    for row in own.to_dict("records"):
        mid=row["match_id"];kickoff=pd.to_datetime(row.get("kickoff_time"),utc=True,errors="coerce")
        state=row.get("schedule_state","CURRENT");revision=row.get("schedule_revision")
        changes=history[history.canonical_match_id.eq(mid)] if not history.empty else history
        provenance={"canonical_source":row.get("source"),"schedule_source":row.get("schedule_source"),
            "schedule_revision":revision if pd.notna(revision) else None,"checked_at":row.get("schedule_checked_at"),"proposals":[]}
        if not changes.empty:
            changes=changes.sort_values("detected_at",kind="stable") if "detected_at" in changes else changes
            provenance["proposals"]=changes[changes.decision.eq("SCHEDULE_DISAGREEMENT")][[c for c in ("proposed_kickoff","decision","revision") if c in changes]].to_dict("records")
            if pd.notna(revision):
                proof=changes[changes.revision.eq(revision)]
                if state=="ACCEPTED_RESCHEDULE" and (len(proof)!=1 or proof.decision.iloc[0]!="ACCEPTED_RESCHEDULE" or pd.to_datetime(proof.proposed_kickoff.iloc[0],utc=True)!=kickoff):
                    raise ValueError("Accepted fixture revision contradicts schedule history")
            elif "schedule_state" not in matches:
                # Injectable fixtures without already-reconciled revision metadata
                # can consume an accepted revision; disputed proposals never win.
                approved=changes[changes.decision.eq("ACCEPTED_RESCHEDULE")]
                if not approved.empty:
                    proof=approved.iloc[-1];old=pd.to_datetime(proof.old_kickoff,utc=True)
                    proposed=pd.to_datetime(proof.proposed_kickoff,utc=True)
                    if kickoff not in (old,proposed):raise ValueError("Accepted revision conflicts with canonical kickoff")
                    kickoff=proposed;state="ACCEPTED_RESCHEDULE";provenance["schedule_revision"]=proof.revision
                if changes.iloc[-1].decision=="SCHEDULE_DISAGREEMENT":state="SCHEDULE_DISAGREEMENT"
        elif state=="ACCEPTED_RESCHEDULE":raise ValueError("Accepted reschedule evidence missing")
        source_status=str(row.get("status","scheduled")).lower()
        if mid in completed_match_ids or truth(row.get("completed")) or source_status in {"finished","complete","completed"}:continue
        period=scoring_period(kickoff.isoformat(),periods) if pd.notna(kickoff) else None
        if period in accepted and source_status not in {"postponed","cancelled"} and state!="POSTPONED_TBD":continue
        unresolved_state=state not in {"CURRENT","ACCEPTED_RESCHEDULE"} or source_status in {"postponed","cancelled"} or pd.isna(kickoff) or kickoff<now
        side="H" if row["home_club_id"]==club_id else "A"
        opponent=row["away_club_id"] if side=="H" else row["home_club_id"]
        rating=strength.get(mid,{})
        valid_rating=rating.get("opponent_id")==opponent and rating.get("home_away")==side
        value=finite(rating.get("fixture_difficulty")) if valid_rating else None
        band=rating.get("fixture_band") if value is not None else None
        band=band if pd.notna(band) else "Unavailable"
        item={"gameweek":period,"match_id":mid,"opponent_id":opponent,
            "opponent":row.get("away_club" if side=="H" else "home_club",opponent),"home_away":side,
            "kickoff_time":kickoff.isoformat() if pd.notna(kickoff) else None,"difficulty":value,"difficulty_band":band,
            "difficulty_confidence":rating.get("fixture_confidence") if value is not None and pd.notna(rating.get("fixture_confidence")) else None,
            "difficulty_source":"stored fixture-ease model" if value is not None else "unavailable or identity mismatch",
            "schedule_status":state if not unresolved_state else state if state not in ACCEPTED else "POSTPONED_OR_UNRESOLVED",
            "source_status":source_status,"provenance":provenance}
        if period is None or pd.isna(kickoff) or kickoff<=now:unresolved.append(item)
        else:items.append(item)
    buckets=[]
    for period in horizon:
        games=sorted([item for item in items if item["gameweek"]==period],key=lambda item:(item["kickoff_time"],item["match_id"]))
        uncertain=any(item["schedule_status"] not in {"CURRENT","ACCEPTED_RESCHEDULE"} for item in games)
        blank_uncertain=bool(unresolved) or any(item["schedule_status"] not in {"CURRENT","ACCEPTED_RESCHEDULE"} for item in items)
        state="unknown" if not known_club or (not games and (not full or blank_uncertain)) else "blank" if not games else "disputed_or_postponed" if uncertain else "double_gameweek" if len(games)>1 else "scheduled"
        buckets.append({"gameweek":period,"fixtures":games,"status":state,"blank":state=="blank", "schedule_complete":full,
            "reason":"Current club unavailable" if not known_club else "Incomplete or unresolved schedule" if state=="unknown" else ""})
    return {"club_id":club_id,"horizon":n,"buckets":buckets,"unresolved_fixtures":unresolved,
        "source":"canonical schedule with revision provenance + Fantrax scoring periods","as_of":str(as_of)}
