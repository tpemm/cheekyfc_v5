#!/usr/bin/env python3
"""Incremental, resumable Bzzoiro acquisition into its own raw namespace."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from integrations.bzzoiro import BzzoiroClient, BzzoiroError, MissingCredential


def now(): return datetime.now(timezone.utc)
def iso(): return now().isoformat()


def atomic_json(value, path):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
        os.replace(name, path)
    finally:
        if os.path.exists(name): os.unlink(name)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def valid_cache(path, event, *, correction_hours=72):
    path = Path(path); meta = path.with_suffix(".meta.json")
    if not path.exists() or not meta.exists(): return False
    try:
        value, info = json.loads(path.read_text(encoding="utf-8")), json.loads(meta.read_text(encoding="utf-8"))
        if info.get("sha256") != digest(value) or int(info.get("event_id")) != int(event["id"]): return False
        acquired = datetime.fromisoformat(info["retrieved_at"])
        kickoff = datetime.fromisoformat(event["event_date"])
        return now() - kickoff > timedelta(hours=correction_hours) or now() - acquired < timedelta(hours=6)
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return False


def store(path, value, event, endpoint):
    atomic_json(value, path)
    atomic_json({"provider": "bzzoiro", "api_version": "v2", "endpoint": endpoint,
                 "event_id": event["id"], "retrieved_at": iso(), "sha256": digest(value)},
                Path(path).with_suffix(".meta.json"))


def acquire(season="2627", *, max_requests=400, client=None):
    client = client or BzzoiroClient()
    root = ROOT / f"data/raw/bzzoiro/{season}"
    quality = ROOT / f"data/quality/season_{season}/bzzoiro_acquisition_latest.json"
    report = {"provider": "bzzoiro", "season": season, "started_at": iso(), "status": "RUNNING",
              "requests": 0, "downloaded": 0, "cache_hits": 0, "failures": []}
    try:
        league, api_season = client.discover_premier_league(2000 + int(season[:2]))
        events = client.all("events/", {"league_id": league["id"], "season_id": api_season["id"], "status": "finished"})
        events = [x for x in events if not x.get("replaced_by")]
        atomic_json({"provider": "bzzoiro", "retrieved_at": iso(), "league": league, "season": api_season,
                     "count": len(events), "results": events}, root / "events.json")
        for event in sorted(events, key=lambda x: x.get("event_date", "")):
            event_dir = root / "events" / str(event["id"])
            for name, endpoint in (("stats", f"events/{event['id']}/stats/"),
                                   ("player_stats", f"events/{event['id']}/player-stats/"),
                                   ("lineups", f"events/{event['id']}/lineups/")):
                path = event_dir / f"{name}.json"
                if valid_cache(path, event): report["cache_hits"] += 1; continue
                if client.request_count >= max_requests: raise BzzoiroError("Bounded request budget exhausted")
                try:
                    store(path, client.get(endpoint).data, event, endpoint); report["downloaded"] += 1
                except BzzoiroError as exc:
                    report["failures"].append({"event_id": event["id"], "endpoint": name, "error": str(exc)})
        report.update({"status": "PASS" if not report["failures"] else "PARTIAL", "league_id": league["id"],
                       "provider_season_id": api_season["id"], "completed_matches": len(events)})
    except (BzzoiroError, MissingCredential) as exc:
        report.update({"status": "PROVIDER_UNAVAILABLE", "error": str(exc)})
    report["requests"] = client.request_count
    report["finished_at"] = iso(); atomic_json(report, quality); print(json.dumps(report, indent=2))
    return 0 if report["status"] in {"PASS", "PARTIAL", "PROVIDER_UNAVAILABLE"} else 1


def main(argv=None):
    parser = argparse.ArgumentParser(); parser.add_argument("--season", default="2627")
    parser.add_argument("--max-requests", type=int, default=400)
    args = parser.parse_args(argv); return acquire(args.season, max_requests=args.max_requests)


if __name__ == "__main__": raise SystemExit(main())
