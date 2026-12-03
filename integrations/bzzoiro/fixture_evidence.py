"""Completed fixture evidence from retained Bzzoiro season discovery."""

import hashlib
import json

import pandas as pd


def completed_observations(root, fixtures, season="2627"):
    path = root / f"data/raw/bzzoiro/{season}/events.json"
    identity = root / f"data/reference/bzzoiro_team_identity_{season}.csv"
    if not path.is_file() or not identity.is_file():
        return []
    raw = path.read_bytes()
    document = json.loads(raw)
    league, season_record = document["league"], document["season"]
    if (document.get("provider") != "bzzoiro" or league["name"] != "Premier League"
            or league["country"] != "England" or league.get("is_women") is not False
            or season_record["year"] != 2000 + int(season[:2])):
        return []
    teams = pd.read_csv(identity)[["bzzoiro_team_id", "club_id"]].drop_duplicates()
    teams = teams.drop_duplicates("bzzoiro_team_id", keep=False).drop_duplicates("club_id", keep=False)
    clubs = teams.set_index("bzzoiro_team_id").club_id.to_dict()
    pairs = fixtures.drop_duplicates(["home_club_id", "away_club_id"], keep=False)
    canonical = pairs.set_index(["home_club_id", "away_club_id"]).match_id.to_dict()
    candidates = {}
    seen_ids = set()
    duplicate_ids = set()
    digest = hashlib.sha256(raw).hexdigest()
    for event in document["results"]:
        event_id = event.get("id")
        if event_id in seen_ids:
            duplicate_ids.add(event_id)
        seen_ids.add(event_id)
        if (not event_id or event.get("league_id") != league["id"] or event.get("season_id") != season_record["id"]
                or event.get("status") != "finished" or event.get("period") != "FT" or event.get("replaced_by")
                or any(not isinstance(event.get(side), int) for side in ("home_score", "away_score"))):
            continue
        home, away = (clubs.get(event.get(f"{side}_team_id")) for side in ("home", "away"))
        match = canonical.get((home, away))
        kickoff = pd.to_datetime(event.get("event_date"), utc=True, errors="coerce")
        if not match or pd.isna(kickoff):
            continue
        candidates.setdefault(match, []).append(dict(
            canonical_match_id=match, provider_match_id=event_id, source="bzzoiro", kind="payload",
            home_club_id=home, away_club_id=away, kickoff=kickoff.isoformat(), status="finished",
            completed=True, validated=True, observed_at=document["retrieved_at"],
            evidence_path=str(path.relative_to(root)), evidence_hash=digest))
    return [items[0] for items in candidates.values()
            if len(items) == 1 and items[0]["provider_match_id"] not in duplicate_ids]
