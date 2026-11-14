"""Explicit schedule-only acquisition into immutable run snapshots."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import pandas as pd

from analytics.teams.soccerdata import normalize_soccerdata_schedule, schedule_quality
from integrations.whoscored.live_refresh import cached_provider_schedule


def fresh_sofascore(destination: Path):
    import soccerdata as sd
    return sd.Sofascore(leagues="ENG-Premier League", seasons="2627", no_cache=True,
                        data_dir=destination).read_schedule(force_cache=False).reset_index()


def fresh_whoscored(destination: Path):
    from integrations.whoscored.session_browser import create_reader, dispose_reader
    reader = create_reader(season="2627", data_dir=destination)
    try:
        reader.read_schedule(force_cache=False)
    finally:
        dispose_reader(reader)
    return cached_provider_schedule(destination)


def acquire_schedules(root, *, fresh=False, now, sofa_fetch=fresh_sofascore, ws_fetch=fresh_whoscored):
    """Cache-only reads never call a fetcher or write. Fresh runs preserve original caches."""
    base = root/"data/raw/schedules/2627"
    latest = base/"latest.json"
    if not fresh:
        if latest.exists():
            metadata = json.loads(latest.read_text())
            path = root/metadata["observations_path"]
            if hashlib.sha256(path.read_bytes()).hexdigest()!=metadata.get('observations_hash'):
                raise ValueError('Schedule observation snapshot hash mismatch')
            observations=pd.read_csv(path)
            for evidence,digest in observations[['evidence_path','evidence_hash']].drop_duplicates().itertuples(index=False,name=None):
                if hashlib.sha256((root/evidence).read_bytes()).hexdigest()!=digest:
                    raise ValueError('Schedule source evidence hash mismatch')
            return observations, metadata
        return pd.DataFrame(), {"status":"STALE","reason":"No qualified schedule acquisition snapshot"}
    run = base/pd.Timestamp(now).strftime("%Y%m%dT%H%M%S%fZ")
    run.mkdir(parents=True, exist_ok=False)
    clubs = pd.read_csv(root/"data/reference/premier_league_clubs_2627.csv")
    frames=[];errors={}
    # A source outage is not evidence against another source. Never relabel an
    # old snapshot as fresh; collect and validate each independent calendar.
    for source,fetch in (("sofascore",sofa_fetch),("whoscored",ws_fetch)):
        try:
            raw=fetch(run/source)
            if source=='sofascore':
                if raw.game_id.isna().any() or raw.game_id.duplicated().any():
                    raise ValueError('Invalid primary provider IDs')
                frame=normalize_soccerdata_schedule(raw,clubs,retrieved_at=now)
                if not schedule_quality(frame,clubs)['complete_380'] or frame[['home_club_id','away_club_id']].isna().any().any():
                    raise ValueError('Incomplete or invalid fresh primary schedule')
            else:
                frame=raw
                if len(frame)!=380 or frame.whoscored_match_id.isna().any() or frame.whoscored_match_id.duplicated().any() or frame[['home_club_id','away_club_id']].isna().any().any():
                    raise ValueError('Incomplete or invalid fresh WhoScored calendar')
            raw.to_csv(run/f'{source}.csv',index=False)
            frames.append((source,frame))
        except Exception as exc:
            chain=[];seen=set();cause=exc
            while cause is not None and id(cause) not in seen:
                seen.add(id(cause));chain.append(f'{type(cause).__name__}: {cause}')
                cause=cause.__cause__ or cause.__context__
            errors[source]=' <- '.join(chain)
    rows=[]
    for source, frame in frames:
        evidence=run/f"{source}.csv"
        digest=hashlib.sha256(evidence.read_bytes()).hexdigest()
        for r in frame.to_dict('records'):
            rows.append({"canonical_match_id":r.get('match_id'),"source":source,"kind":"schedule",
                         "provider_match_id":r.get('provider_match_id',r.get('whoscored_match_id')),
                         "home_club_id":r['home_club_id'],"away_club_id":r['away_club_id'],
                         "kickoff":r.get('kickoff_time',r.get('kickoff')),"status":r.get('status','scheduled'),
                         "observed_at":now,"validated":True,"evidence_path":str(evidence.relative_to(root)),"evidence_hash":digest})
    observations=pd.DataFrame(rows,columns=['canonical_match_id','source','kind','provider_match_id','home_club_id','away_club_id','kickoff','status','observed_at','validated','evidence_path','evidence_hash'])
    observations.to_csv(run/'observations.csv',index=False)
    metadata={"status":"ACQUIRED" if not errors else 'PARTIAL' if frames else 'UNAVAILABLE',"errors":errors,"available_sources":[s for s,_ in frames],"retrieved_at":now,"observations_path":str((run/'observations.csv').relative_to(root)),
              "observations_hash":hashlib.sha256((run/'observations.csv').read_bytes()).hexdigest()}
    (run/'metadata.json').write_text(json.dumps(metadata,indent=2))
    if frames:
        temp=latest.with_suffix('.tmp');temp.write_text(json.dumps(metadata,indent=2));temp.replace(latest)
    return observations,metadata


def payload_observations(root, manifest):
    """Retained evidence only, including rejected native payloads; never promote."""
    from integrations.whoscored.controller import TEAM_NAMES
    base=root/'data/raw/whoscored/2627/poc'; rows=[]
    for row in manifest.to_dict('records'):
        if pd.isna(row.get('whoscored_match_id')):continue
        mid=int(row['whoscored_match_id'])
        native=base/f'_soccerdata_native/events/ENG-Premier League_2627/{mid}.json'
        promoted=base/f'match_{mid}/raw_match.json'
        path=native if native.exists() else promoted
        if not path.exists():continue
        p=json.loads(path.read_text(encoding='utf-8'))
        rows.append({"canonical_match_id":row['canonical_match_id'],"provider_match_id":mid,
                     "source":"whoscored","kind":"payload","home_club_id":TEAM_NAMES.get(p.get('home',{}).get('name','').casefold()),
                     "away_club_id":TEAM_NAMES.get(p.get('away',{}).get('name','').casefold()),
                     "kickoff":p.get('startTime'),"timezone":"Europe/London","status":"completed",
                     "completed":p.get('elapsed')=='FT',"validated":bool(p.get('events')),
                     "observed_at":None,"evidence_path":str(path.relative_to(root)),
                     "evidence_hash":hashlib.sha256(path.read_bytes()).hexdigest()})
    return pd.DataFrame(rows)
