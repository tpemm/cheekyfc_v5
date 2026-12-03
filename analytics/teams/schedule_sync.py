"""Deterministic schedule reconciliation. Pure functions; no acquisition or writes."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd

ACCEPTED = {"CURRENT", "ACCEPTED_RESCHEDULE", "POSTPONED_TBD"}
BLOCKED = {"SCHEDULE_DISAGREEMENT", "PROVIDER_REMAP_REQUIRED", "IDENTITY_CONFLICT", "STALE", "PERIOD_UNRESOLVED"}
HISTORY_COLUMNS = ["canonical_match_id","old_kickoff","proposed_kickoff","old_status","proposed_status",
                   "decision","acceptance_rule","old_fantrax_period","new_fantrax_period","evidence",
                   "event_id","detected_at","revision"]


def utc(value, zone="UTC"):
    if value is None or pd.isna(value) or str(value).strip() == "":
        return None
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(zone, ambiguous="raise", nonexistent="raise")
    return stamp.tz_convert("UTC").isoformat()


def scoring_period(kickoff, periods):
    if kickoff is None:
        return None
    stamp = pd.Timestamp(kickoff)
    starts = pd.to_datetime(periods.period_start, utc=True)
    ends = pd.to_datetime(periods.period_end, utc=True)
    ordered = pd.DataFrame({"start": starts, "end": ends}).sort_values("start")
    if starts.isna().any() or ends.isna().any() or (ends < starts).any() or (ordered.start.iloc[1:].reset_index(drop=True) <= ordered.end.iloc[:-1].reset_index(drop=True)).any():
        raise ValueError("Invalid or overlapping Fantrax scoring windows")
    hit = periods[starts.le(stamp) & ends.ge(stamp)]
    key = "fantrax_gw" if "fantrax_gw" in periods else "period"
    return int(hit.iloc[0][key]) if len(hit) == 1 else None


def _text(value):
    return None if value is None or pd.isna(value) else str(value)


def _provider_id(value):
    text = _text(value)
    return text.removesuffix(".0") if text else None


def reconcile(fixtures, observations, periods, *, now, history=None, max_age_hours=48):
    """Return candidate accepted model and append-only audit; callers commit atomically.

    Observations require source, kind (schedule/payload), observed_at, evidence_path,
    validated, home/away, kickoff, and a canonical ID or a unique season-scoped pair.
    Multiple copies of a provider never constitute independent evidence.
    """
    out = fixtures.copy()
    if out.match_id.duplicated().any():
        raise ValueError("Duplicate canonical fixture identity")
    stamp = pd.Timestamp(utc(now))
    records = []
    old_history = history.copy() if history is not None else pd.DataFrame()
    seen = set(old_history.get("event_id", []))
    for column, default in [("original_kickoff_time", None), ("schedule_state", "STALE"),
                            ("schedule_source", None), ("schedule_checked_at", None),
                            ("schedule_revision", None)]:
        if column not in out:
            out[column] = default
    obs = observations.to_dict("records")
    assigned = {key: [] for key in out.match_id}
    for item in obs:
        mid = _text(item.get("canonical_match_id"))
        if mid is None:
            pair = out[out.home_club_id.eq(item.get("home_club_id")) & out.away_club_id.eq(item.get("away_club_id"))]
            if len(pair) != 1:
                raise ValueError("Ambiguous or unknown schedule home/away pair")
            mid = pair.iloc[0].match_id
        if mid not in assigned:
            raise ValueError(f"Unknown canonical schedule identity: {mid}")
        assigned[mid].append(item)
    for index, row in out.iterrows():
        old = utc(row.kickoff_time)
        if _text(row.original_kickoff_time) is None:
            out.at[index, "original_kickoff_time"] = old
        items = assigned[row.match_id]
        state, rule = "STALE", "no fresh validated schedule evidence"
        fresh, payloads = [], []
        for item in items:
            if (item.get("home_club_id"), item.get("away_club_id")) != (row.home_club_id, row.away_club_id):
                state, rule = "IDENTITY_CONFLICT", "provider clubs differ"
                break
            source = item.get("source")
            expected = row.get(f"{source}_match_id", row.get("provider_match_id") if source == "sofascore" else None)
            if _provider_id(expected) and _provider_id(item.get("provider_match_id")) != _provider_id(expected):
                state, rule = "PROVIDER_REMAP_REQUIRED", "retained and observed provider IDs differ"
                break
            if not item.get("validated", False):
                continue
            item = dict(item, kickoff=utc(item.get("kickoff"), item.get("timezone", "UTC")))
            if item.get("kind") == "payload":
                if item.get("completed"):
                    payloads.append(item)
            else:
                observed = utc(item.get("observed_at"))
                if observed and pd.Timedelta(0) <= stamp-pd.Timestamp(observed) <= pd.Timedelta(hours=max_age_hours):
                    fresh.append(item)
        proposal = old
        proposed_status = row.status
        supporters = []
        if state not in {"IDENTITY_CONFLICT", "PROVIDER_REMAP_REQUIRED"}:
            # Latest observation per provider; equally recent conflicting snapshots block.
            latest = {}
            for item in fresh:
                previous = latest.get(item["source"])
                if previous is None or utc(item["observed_at"]) > utc(previous["observed_at"]):
                    latest[item["source"]] = item
                elif utc(item["observed_at"]) == utc(previous["observed_at"]) and item["kickoff"] != previous["kickoff"]:
                    state, rule = "SCHEDULE_DISAGREEMENT", "conflicting same-provider snapshots"
            fresh = list(latest.values())
            if state != "SCHEDULE_DISAGREEMENT":
                candidates = {}
                for item in fresh:
                    key = (item["kickoff"], "postponed" if item.get("status") in {"postponed", "tbd"} else "scheduled")
                    candidates.setdefault(key, []).append(item)
                accepted = []
                for (kickoff, status), support in candidates.items():
                    sources = {item["source"] for item in support}
                    primary = "sofascore" in sources
                    official = bool(sources & {'official_newcastle', 'official_premierleague'})
                    payload_agrees = kickoff is not None and any(p["kickoff"] == kickoff for p in payloads)
                    unchanged = kickoff == old and status == ("postponed" if row.status in {"postponed", "tbd"} else "scheduled")
                    primary_conflict = any(i["source"] == "sofascore" and (i["kickoff"], "postponed" if i.get("status") in {"postponed", "tbd"} else "scheduled") != (kickoff,status) for i in fresh)
                    retained_provider=(row.schedule_state in ACCEPTED and
                                       _provider_id(row.get('whoscored_match_id')) is not None and 'whoscored' in sources)
                    if (official and not primary_conflict) or (unchanged and (primary or retained_provider)) or (primary and payload_agrees) or (len(sources) >= 2 and not primary_conflict):
                        accepted.append((kickoff, status, support))
                if len(accepted) == 1:
                    proposal, proposed_status, supporters = accepted[0]
                    payload_conflict = any(p["kickoff"] != proposal for p in payloads)
                    if payload_conflict or len(candidates) > 1:
                        state, rule = "SCHEDULE_DISAGREEMENT", "conflicting validated schedule/payload evidence"
                    else:
                        state = "POSTPONED_TBD" if proposal is None or proposed_status == "postponed" else "CURRENT" if proposal == old else "ACCEPTED_RESCHEDULE"
                        rule = "fresh retained provider unchanged" if state == "CURRENT" else "independent schedules agree" if len({x['source'] for x in supporters}) >= 2 else "fresh primary and completed payload agree"
                        if any(i['source']=='official_newcastle' for i in supporters):
                            rule='reviewed official club reschedule announcement'
                        elif any(i['source']=='official_premierleague' for i in supporters):
                            rule='reviewed official league reschedule announcement'
                elif not fresh and row.schedule_state in ACCEPTED and not any(p["kickoff"] != old for p in payloads) and any(p["source"]=="bzzoiro" for p in payloads):
                    state, rule = row.schedule_state, "validated completed Bzzoiro fixture agrees with retained kickoff"
                elif fresh or any(p["kickoff"] != old for p in payloads):
                    state, rule = "SCHEDULE_DISAGREEMENT", "insufficient or conflicting reschedule evidence"
        if state == "SCHEDULE_DISAGREEMENT" and proposal == old:
            alternatives = {i['kickoff'] for i in fresh+payloads if i['kickoff'] != old}
            if len(alternatives) == 1:
                proposal = alternatives.pop()
        period = scoring_period(proposal, periods) if proposal is not None else None
        if state in ACCEPTED and proposal is not None and period is None:
            state, rule = "PERIOD_UNRESOLVED", "accepted kickoff outside Fantrax scoring windows"
        if state in ACCEPTED:
            out.at[index, "kickoff_time"] = proposal
            out.at[index, "date"] = proposal[:10] if proposal else None
            out.at[index, "fantrax_period"] = period
            out.at[index, "status"] = "postponed" if proposed_status == "postponed" else row.status
            if supporters:
                out.at[index, "schedule_source"] = "+".join(sorted({i["source"] for i in supporters}))
                out.at[index, "schedule_checked_at"] = utc(now)
        out.at[index, "schedule_state"] = state
        evidence = [{k:_text(i.get(k)) for k in ("source","kind","provider_match_id","kickoff","status","observed_at","evidence_path","evidence_hash")} for i in items]
        old_period = int(row.fantrax_period) if pd.notna(row.fantrax_period) else None
        meaningful = proposal != old or state not in {"CURRENT"} or old_period != period
        if meaningful:
            event = {"canonical_match_id":row.match_id,"old_kickoff":old,"proposed_kickoff":proposal,
                     "old_status":row.status,"proposed_status":proposed_status,"decision":state,"acceptance_rule":rule,
                     "old_fantrax_period":old_period,"new_fantrax_period":period,
                     "evidence":json.dumps(evidence,sort_keys=True)}
            # Retrieval timestamps may advance on identical checks; do not duplicate the decision.
            fingerprint = {**event,"evidence":json.dumps([{k:v for k,v in e.items() if k not in {"observed_at","evidence_path","evidence_hash"}} for e in evidence],sort_keys=True)}
            # Canonical ordering prevents cache traversal order from creating new events.
            ordered_evidence = sorted(json.loads(fingerprint['evidence']),key=lambda e:json.dumps(e,sort_keys=True))
            fingerprint['evidence'] = json.dumps(ordered_evidence,sort_keys=True)
            eid = hashlib.sha256(json.dumps(fingerprint,sort_keys=True).encode()).hexdigest()
            if eid not in seen:
                records.append({**event,"event_id":eid,"detected_at":utc(now),"revision":eid})
                seen.add(eid)
            out.at[index,"schedule_revision"] = eid
    return out, pd.concat([old_history,pd.DataFrame(records)],ignore_index=True).reindex(columns=HISTORY_COLUMNS)


def require_reconciled(frame, *, now=None):
    """Guard eligible fixtures; future conflicts remain visible without blocking history."""
    now = pd.Timestamp(utc(now or pd.Timestamp.now(tz="UTC")))
    kickoff = pd.to_datetime(frame.get("kickoff_time", frame.get("kickoff")),utc=True,errors="coerce")
    relevant = kickoff.le(now) | kickoff.isna()
    states = frame.get("schedule_state",pd.Series("STALE",index=frame.index))
    checked = pd.to_datetime(frame.get("schedule_checked_at",pd.Series(None,index=frame.index,dtype=object)),utc=True,errors="coerce")
    bad = relevant & (~states.isin(ACCEPTED) | checked.isna() | checked.gt(now) | ((now-checked)>pd.Timedelta(hours=48)))
    if bad.any():
        raise ValueError(f"Schedule synchronization required for {int(bad.sum())} eligible fixtures")


def validate_payload_schedule(payload, row):
    """Strict date validation shared by acquisition and cache checks. No text bypass."""
    state = _text(row.get("schedule_state"))
    if state is not None and state not in ACCEPTED:
        raise ValueError(f"Schedule not reconciled: {state}")
    expected = utc(row.get("kickoff", row.get("kickoff_time", row.get("date"))))
    if expected is None:
        raise ValueError("Schedule kickoff is TBD")
    # startDate is the provider's local calendar date, not a UTC midnight instant.
    local_day = pd.Timestamp(expected).tz_convert("Europe/London").date().isoformat()
    if str(payload.get("startDate", ""))[:10] != local_day:
        raise ValueError("payload date mismatch")
    if payload.get("startTime") and utc(payload["startTime"], "Europe/London") != expected:
        raise ValueError("payload kickoff mismatch")


def acquisition_readiness(root, frame, *, season='2627', now=None):
    """Partition a batch without granting stale fixtures blanket authorization.

    Only a fresh accepted schedule or the existing strict completed-cache proof
    authorizes a row. A historical proof never updates schedule evidence dates.
    """
    from integrations.whoscored.controller import validate_completed_cache
    from integrations.bzzoiro.fixture_evidence import completed_observations
    instant=pd.Timestamp(utc(now or pd.Timestamp.now(tz='UTC')))
    bzz_kickoffs = {item['canonical_match_id']:pd.Timestamp(item['kickoff'])
                    for item in completed_observations(root, frame, season)}
    allowed=[];blocked=[];historical=[]
    for index,row in frame.iterrows():
        kickoff=pd.to_datetime(row.get('kickoff_time'),utc=True,errors='coerce')
        checked=pd.to_datetime(row.get('schedule_checked_at'),utc=True,errors='coerce')
        accepted=row.get('schedule_state') in ACCEPTED and row.get('resolution_status')!='PROVIDER_REMAP_REQUIRED'
        fresh=accepted and pd.notna(kickoff) and pd.notna(checked) and pd.Timedelta(0)<=instant-checked<=pd.Timedelta(hours=48)
        proof=False
        if accepted and pd.notna(kickoff) and kickoff<instant and pd.notna(row.get('whoscored_match_id')):
            proof=validate_completed_cache(root/f'data/raw/whoscored/{season}/poc',row.to_dict())['cache_valid']
        if accepted and pd.notna(kickoff) and kickoff<instant and not proof:
            proof = bzz_kickoffs.get(row.match_id) == kickoff
        if fresh or proof:
            allowed.append(index)
            if proof and not fresh:historical.append(str(row.match_id))
        elif pd.isna(kickoff) or kickoff<=instant:
            blocked.append({'canonical_match_id':str(row.match_id),'state':str(row.get('schedule_state')),'reason':'Fresh reconciled schedule or verified completed payload required'})
    return frame.loc[allowed].copy(),{'blocked_fixtures':blocked,'historical_validated':historical}


def read_sync_guard(root: Path, season="2627", *, canonical_match_id=None, whoscored_match_id=None, now=None, allow_partial=False, through_period=None):
    path = root/f"data/quality/season_{season}/schedule_sync_latest.json"
    report = json.loads(path.read_text()) if path.exists() else {}
    scoped = canonical_match_id is not None or whoscored_match_id is not None
    if through_period is not None:
        if scoped or allow_partial:
            raise ValueError("Choose one fixture validation scope")
        if report.get("status") not in {"CURRENT", "PARTIAL"}:
            raise ValueError("Schedule synchronization is missing or blocked")
        frame = pd.read_csv(root/f"data/models/season_{season}/team_matches_{season}.csv")
        periods = pd.to_numeric(frame["fantrax_period"], errors="coerce")
        kickoffs = pd.to_datetime(frame["kickoff_time"], utc=True, errors="coerce")
        expected = periods.le(through_period)
        if not periods.eq(through_period).any():
            raise ValueError(f"No canonical fixtures for GW{through_period}")
        cutoff_kickoff = kickoffs[expected].max()
        unknown = periods.isna() & (kickoffs.isna() | kickoffs.le(cutoff_kickoff))
        if unknown.any():
            raise ValueError("Unattributed fixtures may fall inside the requested cutoff")
        selected = frame.loc[expected].copy()
        safe, _ = acquisition_readiness(root, selected, season=season, now=now)
        held = set(selected["match_id"]) - set(safe["match_id"])
        if held:
            raise ValueError(f"Schedule synchronization required through GW{through_period}: "
                             + ", ".join(sorted(held)))
        return selected
    if allow_partial and not scoped:
        if not report or report.get('status') not in {'CURRENT','PARTIAL'}:
            raise ValueError('Schedule synchronization is missing or blocked: '+str(report.get('error',report.get('status','missing'))))
        frame=pd.read_csv(root/f'data/models/season_{season}/team_matches_{season}.csv')
        safe,detail=acquisition_readiness(root,frame,season=season,now=now)
        safe.attrs.update(detail)
        return safe
    if not report or report.get('status') == 'UPDATING' or (not scoped and report.get("status") != "CURRENT"):
        raise ValueError("Schedule synchronization is missing or blocked")
    frame = pd.read_csv(root/f"data/models/season_{season}/team_matches_{season}.csv")
    if scoped:
        if canonical_match_id is None or whoscored_match_id is None:
            raise ValueError('Both canonical and provider identity are required')
        frame = frame[frame.match_id.eq(canonical_match_id)].copy()
        if len(frame)!=1 or pd.isna(frame.iloc[0].get('whoscored_match_id')) or int(frame.iloc[0].whoscored_match_id)!=int(whoscored_match_id):
            raise ValueError('PROVIDER_REMAP_REQUIRED: requested identity differs from canonical fixture')
        row = frame.iloc[0].to_dict()
        instant = pd.Timestamp(utc(now or pd.Timestamp.now(tz='UTC')))
        kickoff = pd.to_datetime(row.get('kickoff_time'),utc=True,errors='coerce')
        if pd.notna(kickoff) and kickoff < instant:
            from integrations.whoscored.controller import validate_completed_cache
            verified = validate_completed_cache(root/f'data/raw/whoscored/{season}/poc', row)
            if verified['cache_valid']:
                return frame
        # Explicitly check the selected fixture, including upcoming matches.
        if row.get('schedule_state') not in ACCEPTED:
            raise ValueError('Requested fixture schedule is unresolved')
        checked = pd.to_datetime(row.get('schedule_checked_at'),utc=True,errors='coerce')
        if pd.isna(checked) or checked > instant or instant-checked > pd.Timedelta(hours=48):
            raise ValueError('Schedule synchronization required for requested fixture')
    else:
        _, detail = acquisition_readiness(root, frame, season=season, now=now)
        if detail['blocked_fixtures']:
            raise ValueError(f"Schedule synchronization required for {len(detail['blocked_fixtures'])} eligible fixtures")
    return frame
