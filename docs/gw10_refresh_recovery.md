# GW10 refresh recovery — season 2627

Verified November 13, 2026. Final refresh status: **PARTIAL**. No publication, Git commit, reset, stash, or discard was performed.

## Result

The existing application now reads rebuilt GW1–GW10 products. The successful cache-only completion rebuilt 32 stages using the existing commissioner controller after the controlled live `refresh_all.py --no-publish` run exposed two additional build defects. No replacement application or separate refresh system was created.

| Product / page | Verified state |
|---|---|
| League Hub and Managers | GW1–GW10; 120 manager-week records, 60 authoritative matchups, all 12 managers |
| Players | 7,016 player-week rows through GW10; match participation, match logs, summaries and rates rebuilt |
| WhoScored / Player Pitch | 100/100 completed matches; 2,200 provider and mapped starters; validated event products rebuilt |
| Teams | 200 team-match perspectives for 100 matches; season, manager, formation, venue, Fantasy Allowed and tactical products rebuilt |
| Unified weekly analytics | Rebuilt through GW10 with explicit provider availability and missing Understat values |
| Understat | 40/100 matches retained; 60 matches in GW5–GW10 unavailable |
| Operations Center | PARTIAL refresh and Understat coverage displayed |

Streamlit AppTest rendered League Hub, Managers, Players, Teams and Operations Center without exceptions. The existing UI propagation audit passed, verifying registered services load the produced files. AppTest is a functional render check, not a full browser visual inspection of every subview.

## Newcastle–Everton

Canonical `soccerdata:sofascore:16363909`, WhoScored `1983832`, remains Fantrax period 9. Newcastle's official announcement independently confirms the change from October 31 to **November 2, 2026 at 20:00 GMT**:

https://www.newcastleunited.com/en/news/four-magpies-fixtures-rescheduled-in-october-and-november

The reviewed observation is retained in `data/raw/schedules/2627/official/newcastle_everton_20261102.json`. It enters the existing schedule reconciliation and append-only history with an evidence hash, original observation timestamp, original kickoff, revised kickoff and acceptance rule. It expires as fresh evidence after 48 hours. Conflicting fresh primary evidence still blocks acceptance.

The existing scraper acquired 1,452 events and 40 listed players. The strict completed-cache validator passed identity, home/away teams, kickoff, completion, payload, lineups and checksum checks. SHA-256: `2ea06e487b6448a8b380664b78af11ecd2b67193938251292d2529034e5a3eb5`.

WhoScored coverage is now **100/100**. There are no quarantined eligible completed fixtures. The 31 remaining schedule disagreements concern future fixtures; their original retained kickoffs and disagreement states remain visible. They were not silently rescheduled.

## Understat

The existing validated request boundary rejects HTML, empty responses, malformed JSON and unexpected schemas before replacing a native cache. It atomically stores only validated responses and retains content-addressed rejected-response diagnostics. The local wrapper needed one additional fix: soccerdata keys league registration by the concrete class name, so the safe subclass must retain the name `Understat`.

A bounded retry after that fix returned `PROVIDER_UNAVAILABLE`, reason `HTML maintenance response`, endpoint `https://understat.com/getLeagueData/EPL/2026`. All 40 valid historical match caches remain intact. Missing-only backfill remains enabled; historical rechecks are capped at 10 per invocation. Maintenance responses are not retried repeatedly.

GW5–GW10 xG, xA and xGI remain null. No alternate provider was inserted into Understat fields. Team and player season totals and tactical xG rates are withheld when coverage is incomplete, rather than summing the available games as a full season or changing denominators. Fully absent reciprocal xG is valid missingness; a one-sided or inconsistent reciprocal value still fails validation.

## Files changed in this recovery

These edits extend the existing dirty working tree; pre-existing modifications were retained.

| Files | Purpose |
|---|---|
| `scripts/weekly_commissioner_refresh.py` | Permit validated builds after provider acquisition failures; preserve schedule partitions and quarantine reporting; PASS/PARTIAL/FAIL reporting; commit independently valid core products before advanced dependencies; withhold participation-dependent rebuilds if WhoScored coverage is incomplete |
| `core/services/refresh_execution.py` | Retain official/live authority checks, verify active player identities against independent live scoring, and write fixture-level coverage |
| `core/services/refresh_status.py` | Display PARTIAL and incomplete Understat coverage accurately |
| `analytics/teams/schedule_sync.py`, `scripts/sync_fixture_schedule.py` | Audited reviewed official schedule evidence, with freshness and conflict rules preserved |
| `scripts/build_whoscored_live_products.py` | Require strict completed-cache and schedule validation; apply the narrowly guarded Lewis/Louie Koumas alias; suppress incomplete xG profile aggregates |
| `fantrax/scraping/scrape_understat_to_csv.py` | Fix safe reader registration without editing installed soccerdata |
| `scripts/refresh_understat_live.py` | Bound historical rechecks while preserving missing-only acquisition |
| `scripts/build_understat_live_products.py`, `fantrax/live/understat_live.py` | Exclude unresolved fixtures from analytical attribution; retain explicit integrity and coverage diagnostics |
| `fantrax/live/pipeline.py` | Produce the canonical `Draw` winner label expected by matchup validation |
| `fantrax/live/player_performance.py`, `fantrax/live/analytics.py`, `scripts/build_current_player_participation.py` | Prevent incomplete Understat sums from becoming season/player/manager totals and rates |
| `analytics/teams/canonical.py`, `analytics/teams/tactical.py` | Preserve missing xG and require complete coverage for aggregate xG metrics |
| `tests/test_refresh_all.py`, `tests/test_gw10_partial_refresh.py`, `tests/test_schedule_synchronization.py`, `tests/test_participation_identity_gates.py`, `tests/test_sprint_99c_team_tactical.py` | Regression coverage; replace obsolete fixed-GW sample expectations with current data-grain and confidence invariants |
| Current-season model/quality/reference outputs, official evidence and this report | Normal builder outputs, identity mapping, audited schedule history and validation evidence |

The existing `integrations/understat_responses.py` validator was inspected and tested; it was already present and was reused.

## Validation

- Final focused suite: **145 passed** (`.test_artifacts/gw10_final_tests.log`).
- Final GW10 audit: **PASS** (`data/quality/season_2627/gw10_recovery_validation_2627.json`).
- All 120 official matchup totals agree with independent live player-scoring totals.
- All 12 managers have 10 weekly records and six matchups per period.
- GW8 has 131 active fantasy players: one manager genuinely fielded ten, independently confirmed in both export and live scoring. Other periods have 132. No player was fabricated to meet a fixed row count.
- All 100 WhoScored payloads pass strict validation; participation has 2,200 mapped starters and 3,973 roster participation observations.
- Understat retains 40 matches; 120 of the 200 team perspectives have unavailable xG. GW5–GW10 weekly xG/xA/xGI are null.
- Hash comparison found **no changes across 49 protected historical model and Understat raw files**. Finalized period acquisition remains protected by the existing period planner.
- UI propagation and all five page smoke checks passed (`data/quality/season_2627/gw10_page_smoke_2627.json`).
- Syntax checks and `git diff --check` passed. Streamlit emitted existing deprecation/type-conversion warnings but no page exceptions.

The first controlled production run correctly failed its core gate because tied matchups were labeled `TIE` rather than `Draw`. A cache-only build then caught one unmapped starter, Lewis Koumas, whose Fantrax name is Louie Koumas. A reviewed exact-ID/name/club alias resolved it; no fuzzy-name bypass was added. Liverpool's official player record is https://www.liverpoolfc.com/teams/mens-team/lewis-koumas . Subsequent existing-pipeline cache-only completion passed the build and integrity gates. The live acquisition was not repeated wholesale.

## Remaining limitations and publication

**Not ready to publish as a fully complete, fully reconciled GW10 release.** The app is ready for local review as a clearly labeled PARTIAL update.

1. Understat remains unavailable for 60 GW5–GW10 matches.
2. **59 manager-period detailed CSV totals differ from the independently agreeing official/live totals.** Those remain explicitly classified `SOURCE_STATE_DIFFERENCE` in `fantrax_matchup_three_way_reconciliation_2627.csv`. Official/live disagreement remains a hard failure. Fantasy matchup/manager results use the validated authority, while detailed player statistics retain their documented source semantics; the CSV differences are not represented as exact three-way reconciliation. Publication remains withheld.
3. Future schedule disagreements remain unresolved and retain their disagreement states.

Exact fixture-level provider coverage is in `data/quality/season_2627/refresh_fixture_coverage_2627.csv`. The final controller report is `data/quality/season_2627/smart_refresh_latest.json`. The controlled live-run report was retained separately as `.test_artifacts/gw10_controlled_production_report.json`.

No immediate command is required to view the updated app. To retry provider recovery through the same workflow, run:

```powershell
.\.venv\Scripts\python.exe scripts/refresh_all.py --no-publish
```

The existing one-command entry point remains the workflow. Nothing was committed or published.
