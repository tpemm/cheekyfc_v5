"""Read retained Bzzoiro fixture participation independently of Fantrax scoring."""
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

import pandas as pd

from analytics.players.metric_contracts import finite
from analytics.players.windows import truth


def confirmed_squad(payload, team_id, stats):
    """Require explicit lineup and matched reported minutes for every squad member."""
    if payload.get("lineup_status") != "confirmed":
        return {}, False
    sides = [s for s in payload.get("lineups", {}).values() if s.get("team_id") == team_id]
    if len(sides) != 1:
        return {}, False
    side = sides[0]
    xi = [p["id"] for p in side.get("players", ())]
    bench = [p["id"] for p in side.get("substitutes", ())]
    if len(xi) != 11 or not bench or len(set(xi + bench)) != len(xi + bench):
        return {}, False
    roles = {pid: "start" for pid in xi if stats.get(pid, 0) > 0}
    roles.update({pid: "substitute" if stats[pid] > 0 else "unused_bench"
                  for pid in bench if pid in stats})
    complete = len(bench) == 9 and set(xi + bench) == set(stats) and all(stats[pid] > 0 for pid in xi)
    if not complete:
        roles = {pid: role for pid, role in roles.items() if role != "unused_bench"}
    return roles, complete


def summarize_fixtures(rows):
    if not rows:
        return None
    positive = [r for r in rows if r["role"] in {"start", "substitute", "appearance"}]
    if not positive and any(r["role"] == "unknown" for r in rows):
        return None
    starts = sum(r["role"] == "start" for r in positive)
    subs = sum(r["role"] == "substitute" for r in positive)
    if positive and any(r["role"] == "unknown" for r in rows):
        role = "unknown"
    elif positive:
        role = ("start" if starts == len(positive) else "substitute" if subs == len(positive)
                else "mixed" if starts + subs == len(positive) else "unknown")
    else:
        role = "unused_bench" if any(r["role"] == "unused_bench" for r in rows) else "nonappearance"
    return dict(appearances=len(positive), starts=starts if starts + subs == len(positive) else None,
                substitutes=subs if starts + subs == len(positive) else None, role=role,
                minutes=sum(r["minutes"] for r in positive) if all(r["role"] != "unknown" for r in rows) else None,
                source="Validated Bzzoiro fixture participation", fixture_observations=rows)


def _read_lineups(root, event, cutoff):
    base = root / "data/raw/bzzoiro/2627/events" / str(event)
    try:
        raw = (base / "lineups.json").read_bytes()
        meta = json.loads((base / "lineups.meta.json").read_bytes())
        payload = json.loads(raw)
        stamp = pd.to_datetime(meta["retrieved_at"], utc=True)
        if (meta.get("provider") == "bzzoiro" and payload.get("event_id") == event
                and meta.get("event_id") == event and stamp <= cutoff):
            return payload, stamp.isoformat(), sha256(raw).hexdigest()
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}, None, None


def _packaged_squads(root):
    path = root / "data/reference/bzzoiro_confirmed_squads_gw11_12_2627.json"
    if not path.is_file():
        return {}
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("schema_version") != 1 or document.get("season_id") != "2627":
        raise ValueError("Unrecognized packaged Bzzoiro squad evidence")
    return document["events"]


def _confirmed_lineups(root, event, cutoff, packaged):
    entry = packaged.get(str(event))
    if entry is None:
        return _read_lineups(root, event, cutoff)
    stamp = pd.to_datetime(entry["retrieved_at"], utc=True)
    if stamp > cutoff:
        return {}, None, None
    sides = {
        side: {"team_id": row["team_id"],
               "players": [{"id": pid} for pid in row["starting_ids"]],
               "substitutes": [{"id": pid} for pid in row["bench_ids"]]}
        for side, row in entry["lineups"].items()
    }
    return {"lineup_status": "confirmed", "lineups": sides}, stamp.isoformat(), entry["local_lineup_sha256"]


def fixture_participation(root, weekly, fixtures, clubs, periods, cutoff):
    """Return fixture-backed period evidence, plus a club/fixture inventory."""
    root = Path(root)
    model = root / "data/models/season_2627/bzzoiro_player_match_2627.csv"
    if not model.is_file():
        return {}, []
    data = pd.read_csv(model, low_memory=False)
    needed = {"fixture_validated", "payload_usable", "minutes_state", "source_retrieved_at",
              "player_snapshot_status", "period_finished_at", "payload_sha256", "fantrax_period"}
    if not needed.issubset(data):
        return {}, []
    refs = root / "data/reference"
    registry = pd.read_csv(refs / "player_registry_2627.csv", dtype=str)
    registry = registry.loc[registry.season_id.eq("2627") & registry.fantrax_player_id.notna()]
    cross = defaultdict(set)
    for row in registry.itertuples():
        cross[row.registry_player_id].add(row.fantrax_player_id)
        cross["FTX-" + row.fantrax_player_id.upper()].add(row.fantrax_player_id)
    bzz_ids = pd.read_csv(refs / "bzzoiro_player_identity_2627.csv")
    ids = defaultdict(set)
    stable = bzz_ids.loc[bzz_ids.identity_status.eq("MAPPED")
                         & ~bzz_ids.bzzoiro_player_id.duplicated(keep=False)]
    for row in stable.itertuples():
        for pid in cross.get(row.canonical_player_id, ()):
            ids[pid].add(int(row.bzzoiro_player_id))
    event_map = pd.read_csv(refs / "bzzoiro_event_identity_2627.csv")
    match_by_event = dict(event_map.loc[~event_map.bzzoiro_event_id.duplicated(keep=False),
                                       ["bzzoiro_event_id", "canonical_match_id"]].itertuples(index=False, name=None))
    period_club = clubs.set_index("fantrax_code").canonical_club_id.to_dict()
    schedule = fixtures.loc[fixtures.fantrax_period.isin(periods)]
    raw_time = pd.to_datetime(data.source_retrieved_at, utc=True, errors="coerce")
    finished = pd.to_datetime(data.period_finished_at, utc=True, errors="coerce")
    retained = data.player_snapshot_status.eq("RETAINED") & data.period_finished_at.isna()
    data = data.loc[data.fixture_validated.map(truth) & data.payload_usable.map(truth)
                    & raw_time.le(cutoff) & (finished.le(cutoff) | retained)
                    & data.fantrax_period.isin(periods)]
    # Newly validated player snapshots carry decisions absent from the older
    # event crosswalk. Require unique event-to-fixture and fixture-to-event keys.
    snapshot = data[["bzzoiro_event_id", "canonical_match_id"]].drop_duplicates()
    snapshot = snapshot.loc[~snapshot.bzzoiro_event_id.duplicated(keep=False)
                            & ~snapshot.canonical_match_id.duplicated(keep=False)]
    accepted_events = {row.bzzoiro_event_id: row.canonical_match_id for row in snapshot.itertuples()
                       if match_by_event.get(row.bzzoiro_event_id, row.canonical_match_id) == row.canonical_match_id}
    stat_rows = dict(tuple(data.groupby(["canonical_match_id", "club_id"])))
    mapped_positive = data.loc[data.identity_status.eq("MAPPED")
                               & pd.to_numeric(data.minutes, errors="coerce").gt(0)]
    positive_clubs = mapped_positive.groupby(["bzzoiro_player_id", "fantrax_period"]).club_id.agg(set).to_dict()
    opportunities = defaultdict(list)
    inventory = []
    lineups = {}
    packaged = _packaged_squads(root)
    for fixture in schedule.itertuples():
        for club in (fixture.home_club_id, fixture.away_club_id):
            gw = int(fixture.fantrax_period)
            rows = stat_rows.get((fixture.match_id, club), data.iloc[:0])
            rows = rows.loc[rows.fantrax_period.eq(gw)]
            if not rows.empty:
                unique_event = rows.bzzoiro_event_id.unique()
                if len(unique_event) != 1 or accepted_events.get(unique_event[0]) != fixture.match_id:
                    rows = rows.iloc[:0]
            stats, roles, complete, observations = {}, {}, False, {}
            lineup_stamp = lineup_hash = None
            xi_count = bench_count = None
            if not rows.empty:
                event = int(rows.bzzoiro_event_id.iloc[0])
                teams = rows.bzzoiro_team_id.unique()
                if event not in lineups:
                    lineups[event] = _confirmed_lineups(root, event, cutoff, packaged)
                payload, lineup_stamp, lineup_hash = lineups[event]
                known = rows.loc[~rows.bzzoiro_player_id.duplicated(keep=False)
                                 & rows.minutes_state.isin(["REPORTED_VALUE", "REPORTED_ZERO"])]
                for row in known.itertuples():
                    minutes = finite(row.minutes)
                    if minutes is not None and minutes >= 0:
                        stats[row.bzzoiro_player_id] = minutes
                        observations[row.bzzoiro_player_id] = row
                if len(teams) == 1 and payload.get("lineup_status") == "confirmed":
                    blocks = [side for side in payload.get("lineups", {}).values() if side.get("team_id") == teams[0]]
                    if len(blocks) == 1:
                        xi_count = len(blocks[0].get("players", ()))
                        bench_count = len(blocks[0].get("substitutes", ()))
                    if len(stats) == len(rows):
                        roles, complete = confirmed_squad(payload, teams[0], stats)
            opportunities[gw, club].append((fixture.match_id, stats, roles, complete, observations,
                                             lineup_stamp, lineup_hash))
            inventory.append(dict(period=gw, fixture=fixture.match_id, club=club,
                                  lineup_present=bool(lineup_stamp), starting_xi=xi_count, bench=bench_count,
                                  complete_squad_outcomes=complete,
                                  explicit_substitution_timeline=False, stats_rows=len(rows),
                                  mapped_rows=int(rows.identity_status.eq("MAPPED").sum())))
    result = {}
    own = weekly.loc[weekly.period.isin(periods) & weekly.season_id.astype(str).eq("2627")]
    for row in own.loc[~own.duplicated(["fantrax_player_id", "period"], keep=False)].itertuples():
        pid = str(row.fantrax_player_id)
        candidates = ids.get(pid, ())
        if len(candidates) != 1:
            continue
        bzz_id = next(iter(candidates))
        club = period_club.get(row.club)
        # A same-period appearance for another club makes weekly club evidence
        # insufficient for an absence inference or a complete period total.
        if positive_clubs.get((bzz_id, row.period), set()) - {club}:
            continue
        per_fixture = []
        for mid, stats, roles, complete, obs, lineup_stamp, lineup_hash in opportunities[row.period, club]:
            entry = obs.get(bzz_id)
            minutes = stats.get(bzz_id)
            role = roles.get(bzz_id, "appearance" if minutes is not None and minutes > 0 else
                             "nonappearance" if complete and bzz_id not in stats else "unknown")
            if role in {"nonappearance", "unused_bench"} and finite(row.fantasy_points) not in (None, 0):
                role = "unknown"
            # The mapped source must resolve to this player, including registry aliases.
            if entry is not None and (entry.identity_status != "MAPPED"
                                      or cross.get(entry.canonical_player_id) != {pid}):
                role, minutes = "unknown", None
            per_fixture.append(dict(fixture=mid, club=club, role=role,
                                    minutes=minutes if role != "unknown" else None,
                                    retrieved_at=entry.source_retrieved_at if entry is not None else
                                    (str(max(r.source_retrieved_at for r in obs.values())) if obs else None),
                                    payload_sha256=entry.payload_sha256 if entry is not None else None,
                                    lineup_retrieved_at=lineup_stamp, local_lineup_sha256=lineup_hash))
        fact = summarize_fixtures(per_fixture)
        if fact is not None:
            result[pid, int(row.period)] = fact
    return result, inventory


def manager_fixture_context(root, gameweek, *, as_of=None):
    """Context for the existing lineup review, never an input to its optimizer."""
    from analytics.players.windows import completed_periods
    from core.services.player_overview import _frames, _paths, _signatures

    fixtures, _, periods, status, _, clubs, _, weekly = _frames(str(root), _signatures(_paths(root)))
    cutoff = pd.Timestamp.now(tz="UTC") if as_of is None else pd.to_datetime(as_of, utc=True)
    if gameweek not in completed_periods(periods, status, cutoff):
        return {}
    observations, _ = fixture_participation(root, weekly, fixtures, clubs, (gameweek,), cutoff)
    labels = {"start": "Started", "substitute": "Came on", "appearance": "Appeared",
              "unused_bench": "Unused substitute", "nonappearance": "DNP", "unknown": "Unknown"}
    return {pid: " / ".join(labels[row["role"]] for row in fact["fixture_observations"])
            for (pid, _), fact in observations.items()}
