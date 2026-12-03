"""Publication contract for one complete, source-labeled club xG/xGA window."""

from pathlib import Path
import json

import pandas as pd

from analytics.teams.schedule_sync import read_sync_guard
from integrations.bzzoiro.fixture_evidence import completed_observations


def club_expected_path(season):
    return f"data/models/season_{season}/club_expected_by_match_{season}.csv"


def bzzoiro_native_xg(root, season, completed, scope):
    from scripts.refresh_bzzoiro_live import valid_cache

    observations = completed_observations(root, completed, season)
    native = {}
    for item in observations:
        match, event = item["canonical_match_id"], item["provider_match_id"]
        if pd.Timestamp(item["kickoff"]) != pd.Timestamp(scope.at[match, "kickoff_time"]):
            continue
        path = root / f"data/raw/bzzoiro/{season}/events/{event}/stats.json"
        if not valid_cache(path, {"id": event, "event_date": item["kickoff"]}):
            continue
        stats = json.loads(path.read_bytes()).get("stats", {})
        for side in ("home", "away"):
            xg = stats.get(side, {}).get("xg") or {}
            if xg.get("estimated") is False:
                native[(match, item[f"{side}_club_id"], event)] = xg.get("actual")
    return native


def club_expected_product(root, season, cutoff):
    root = Path(root)
    fixtures = read_sync_guard(root, season, through_period=cutoff)
    completed = fixtures[fixtures["status"].ne("postponed")]
    kickoffs = pd.to_datetime(completed["kickoff_time"], utc=True, errors="coerce")
    if not kickoffs.le(pd.Timestamp.now(tz="UTC")).all():
        raise ValueError("Club expected cutoff includes fixtures without a past kickoff")
    scope = completed.set_index("match_id")
    if scope.empty or scope.index.has_duplicates:
        raise ValueError("Club expected goals has no unique validated fixture scope")
    expected = {(match, row[side]) for match, row in scope.iterrows()
                for side in ("home_club_id", "away_club_id")}
    match_column = "canonical_match_id"
    path = root / f"data/models/season_{season}/understat_team_match_{season}.csv"
    for source in ("Understat", "Bzzoiro"):
        if source == "Understat":
            if not path.is_file():
                continue
            rows = pd.read_csv(path).rename(columns={"canonical_club_id": "club_id"})
        else:
            native = bzzoiro_native_xg(root, season, completed, scope)
            rows = pd.DataFrame([(match, club, value) for (match, club, _), value in native.items()],
                                columns=[match_column, "club_id", "xg"])
        if not {match_column, "club_id", "xg"}.issubset(rows):
            continue
        rows = rows[rows[match_column].isin(scope.index)].copy()
        scores = pd.to_numeric(rows["xg"], errors="coerce")
        if (len(rows) != len(expected) or set(zip(rows[match_column], rows["club_id"])) != expected
                or not (scores.ge(0) & scores.lt(float("inf"))).all()):
            continue
        rows["xg"] = scores
        rows["xga"] = rows.groupby(match_column)["xg"].transform("sum") - scores
        rows["xga_method"] = "same-model opponent xG"
        rows["fantrax_period"] = rows[match_column].map(scope["fantrax_period"]).astype(int)
        rows["source"] = source
        rows["model"] = ("Understat native xG" if source == "Understat" else "Bzzoiro native xg.actual")
        rows["verified_through_period"] = cutoff
        return rows[[match_column, "club_id", "fantrax_period", "xg", "xga", "xga_method", "source", "model",
                     "verified_through_period"]].sort_values(["fantrax_period", match_column, "club_id"])
    raise ValueError("Club xG/xGA requires complete same-model coverage. Retain its previous verified cutoff.")


if __name__ == "__main__":
    import argparse
    from integrations.whoscored.workflows import atomic_csv

    parser = argparse.ArgumentParser(description="Prepare the candidate club expected publication product")
    parser.add_argument("--cutoff", type=int, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    try:
        product = club_expected_product(root, "2627", args.cutoff)
    except ValueError as exc:
        parser.exit(2, f"{exc}\n")
    destination = root / club_expected_path("2627")
    atomic_csv(product, destination)
    print(f"{product.source.iat[0]} | {len(product)} club-fixture observations | GW{args.cutoff}")
