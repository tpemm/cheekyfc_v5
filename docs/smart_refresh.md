# Smart Refresh — current implementation

Normal PowerShell command, from the project root:

```powershell
.\.venv\Scripts\python.exe scripts/refresh_all.py
```

## Architecture reused

`refresh_all.py` delegates to `weekly_commissioner_refresh.py`. The normal
commissioner and desktop entry points use this shared controller. Explicit
legacy commissioner finalization/skip-provider operations remain available.
Existing provider scripts, schedule synchronization, cache reconciliation,
model builders, maturity rules and allowlisted publisher remain the authorities.
No provider integration or analytics model is replaced.

Files added: `scripts/refresh_all.py`, `core/services/refresh_execution.py`,
`tests/test_refresh_all.py`, and this document.

Existing files changed for this implementation:

- `scripts/weekly_commissioner_refresh.py`, `scripts/refresh_desktop_sources.py`
- `scripts/weekly_advanced_refresh.py`, `scripts/refresh_understat_live.py`
- `core/services/smart_refresh.py`, `core/services/refresh_status.py`,
  `core/services/refresh_publisher.py`
- `fantrax/live/weekly_acquisition.py`, `fantrax/live/player_performance.py`
- `fantrax/scraping/scrape_understat_to_csv.py`
- `integrations/whoscored/cache_reconciliation.py`
- `config/refresh_publish_manifest.json`
- `tests/test_smart_refresh.py`, `tests/test_weekly_fantrax_acquisition.py`,
  `tests/test_gw3_refresh_repairs.py`

Pre-existing development changes in these and other files were preserved.

`core/services/refresh_execution.py` supplies read-only period/state policy,
logged subprocess execution, an OS lock, content checkpoints, model-generation
recovery and produced-artifact gates. These are orchestration utilities, not
another acquisition/build pipeline.

## Automatic selection

The active season comes from the existing live-season configuration; registered
builders currently support only 2627. Fantrax scoring-period boundaries select
all current overlapping periods and missing/unfinalized completed periods,
rather than assuming current GW minus one. Valid finalized periods are protected.
Current periods are eligible for hourly polls, completed unfinalized periods for
daily correction checks. Elapsed periods are marked complete pending corrections,
not implicitly commissioner-finalized.

Match reporting separates scheduled, live-or-recent, validated completed,
awaiting-provider and postponed/unknown fixtures. Kickoff alone never proves
completion. The existing WhoScored maturity delay remains 210 minutes after
kickoff; this version does not request in-match WhoScored event updates.

## Schedule and cache integration

Normal runs refresh Fantrax scoring-period metadata, then run fresh schedule
synchronization with apply. Each calendar is attempted independently. If one
provider is unavailable, a fresh observation from the retained WhoScored identity
can confirm an unchanged accepted fixture; a changed kickoff still requires the
existing corroboration rules. Provider errors remain visible and prevent automatic
publication. Conflicting observations and provider remaps remain blocked.

With no fresh calendar, the last accepted foundation is preserved. Only fresh
accepted fixtures or strict checksum/identity/club/kickoff/completion-validated
historical payloads authorize acquisition. Historical proof does not refresh the
schedule evidence timestamp. Batch acquisition is scoped to that safe subset;
future disagreements do not block unrelated completed fixtures. Independent
Fantrax acquisition can proceed during an outage. Any unresolved eligible fixture
withholds model promotion and publication; successful raw acquisitions are retained
for the next run. The default global guard remains strict.
Canonical/provider identities, strict payload dates, schedule history and
scoring-period attribution remain under the existing synchronization guards.
Future disagreements retain the existing guard behavior; remaps remain blocked.

The existing cache-only WhoScored reconciler runs automatically. Validated
historical caches do not require browser acquisition. Cache-only mode also runs
that local reconciler; plan mode never writes it.

## Acquisition policy

Fantrax standings/rosters use existing acquisition, with selected weekly exports
and official matchups. Incomplete manager corrections cannot overwrite a valid
period. Understat planning now includes HISTORICAL_VALIDATED fixture eligibility.
Its missing-only scraper receives explicit due correction IDs, validates
player-match uniqueness and both match sides before writes, and retains the
provider's match-level club identity. Unchanged correction checks become STABLE.

WhoScored acquires missing/failed matches and preliminary matches whose recheck
is due, using the existing bounded acquisition controller. The acquire-only
option leaves model ordering to the commissioner. Existing explicit forced
provider commands are retained.

Subprocess stages have timeouts and log locally; safe acquisition stages have
one retry with backoff. Provider failures preserve successful raw acquisition,
stop model promotion and are reported as failures. Provider-reported delayed
availability is incomplete/WARN, never full completion.

## Model order and recovery

Core Fantrax → Understat → WhoScored → identity/correction audits → core,
Understat and WhoScored identity propagation → participation → unified weekly
→ team analytics → tactical → per-period semantic audit → UI propagation →
refresh status.

The identity propagation pass prevents registry repairs from leaving dependants
one build behind. Content fingerprints skip the entire build chain only when
inputs and output files match the last accepted checkpoint. This is conservative:
individual unchanged builders within a changed dependency chain are not skipped.

A durable checkpoint preserves the prior generated model generation and known
builder-owned identity references. Failed builds/gates restore those products;
raw acquisitions and diagnostic reports remain. Interrupted generations recover
at the next invocation. Before usable provider matches exist, core Fantrax can
build independently and advanced coverage remains WARN.

## Quality and publication

The controller reads actual gate artifacts, not only process exit codes:
Fantrax source checksums/coverage, core validation, official matchup agreement,
manager/week and active-XI counts, participation, cached-match propagation,
Understat attribution/reciprocity, identity/display checks, team reciprocity and
UI propagation. Corrections are reported for the selected period set.

FAIL stops publication and restores the prior model generation. WARN retains
usable local products but withholds full completion/publication. PASS can invoke
the existing publisher. The publisher still blocks unrelated dirty files, staged
changes and disallowed repository states. Period templates can cover all selected
periods; exact path/sensitive-data checks are unchanged. A publication blocker
does not discard a successful local refresh.

Machine report: `data/quality/season_2627/smart_refresh_latest.json`.
Local logs/checkpoints/recovery copies: `.test_artifacts/` (not published).

## Diagnostics and first safe test

Validation: 114 focused offline tests passed across the controller, Fantrax
weekly acquisition, schedule synchronization, historical cache validation,
WhoScored workflows, Understat attribution and desktop delegation. `git diff
--check` passed. The three identified unrelated development files retained
their original hashes; no files were staged or committed.

The read-only production plan found 50 validated WhoScored caches, 40 cached
Understat matches, 59 currently eligible fixtures and current Fantrax period 6.
This is calendar-driven planning, not evidence that new provider data was acquired.

```powershell
.\.venv\Scripts\python.exe scripts/refresh_all.py --plan --cache-only
```

This is the first recommended production inspection: no acquisition, rebuilding,
reconciliation writes or publication. `--cache-only` without `--plan` **does write**
local manifests/models/reports. `--no-publish` still allows acquisition and builds.
No production refresh is certified by the offline tests alone.

## Remaining limits

- Existing provider maturity delays remain; WhoScored in-match event acquisition
  is not implemented. Live Fantrax and preliminary post-match products are supported.
- STABLE/historical provider caches are not periodically force-scraped; existing
  explicit correction mechanisms remain available. Automatically detecting every
  late provider correction would require a reviewed bounded recheck policy.
- All existing builders must tolerate the current source subset. A builder's
  strict failed gate retains the old generation rather than weakening validation.
- Model recovery is rollback/restart protection, not atomic visibility across
  every CSV to a concurrently reading Streamlit process. Other legacy writers do
  not yet share the Smart Refresh lock.
- Initial authentication and provider access must already work. Acquisition errors
  cannot be resolved by planner logic. Publication remains subject to existing
  allowlists and unrelated-development blockers.
- The configured live season and several builders remain specific to 2627.

## Implementation validation incident

During the first offline test run, an outdated desktop-wrapper mock unexpectedly
entered the new controller. At 2026-10-12 01:55 UTC it fetched Fantrax league
metadata and attempted schedule acquisition. Sofascore returned HTTP 403;
synchronization stopped before match acquisition, foundation promotion, models or
publication. Four production files were written: the league metadata and its
metadata sidecar, `schedule_sync_latest.json` (BLOCKED), and
`smart_refresh_latest.json` (FAIL). They were not silently reconstructed or reset.
The wrapper now uses the existing subprocess boundary; its tests mock that
boundary, and new controller tests forbid real subprocesses. This incident
violated the requested no-acquisition/no-production-write boundary.
