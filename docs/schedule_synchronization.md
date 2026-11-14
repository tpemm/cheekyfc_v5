# Current-season schedule synchronization

Canonical identity is `soccerdata:sofascore:<game_id>` and never includes kickoff.
`team_matches_2627.csv` remains the authoritative accepted fixture product.
Its original kickoff is immutable; `kickoff_time` and `date` represent the accepted
current schedule. Competition round is preserved. Fantrax period is derived from
the accepted UTC kickoff and authoritative league scoring windows.

The weekly commissioner pipeline now acquires Fantrax sources, synchronizes
schedule calendars, and only then performs core/advanced acquisition and builds.
An eligible unresolved schedule or failed source refresh blocks the dependency.
Standalone advanced and single-match commands require a successful recent sync.

## Separate review and application

Read-only, no network, no product writes:

```powershell
.\.venv\Scripts\python.exe scripts/sync_fixture_schedule.py --season 2627 --cache-only
```

Explicit calendar acquisition and reconciliation preview (writes immutable raw
schedule snapshots only, not model products or match payloads):

```powershell
.\.venv\Scripts\python.exe scripts/sync_fixture_schedule.py --season 2627 --fresh
```

Apply those observations, without another calendar acquisition:

```powershell
.\.venv\Scripts\python.exe scripts/sync_fixture_schedule.py --season 2627 --cache-only --apply
```

The weekly pipeline uses `--fresh --apply`. These commands do not acquire player
or match-event data. They do not retry Forest–Coventry. Reconciliation reads
existing completed payloads, including rejected native payloads, as evidence but
never promotes them. Default preview returns exit code 2 when blocked.

## Evidence and safety

Freshness is a successful source observation within 48 hours. Two cached copies
of the same provider do not constitute independent evidence. A changed kickoff
requires fresh primary schedule plus agreeing completed payload, or two independent
validated schedules with no authoritative conflict. Payload-only disagreement is
blocked. Club conflicts and provider ID changes are separately reported.

Naive WhoScored match timestamps use Europe/London, including DST. UTC fixture
timestamps are retained. Both acquisition and cache validation compare the payload
against the accepted fixture; `rescheduled` in free text grants no exemption.

Raw calendars and observation evidence live under `data/raw/schedules/2627/<run>/`.
The original Sofascore and WhoScored caches remain intact. Accepted source selection
is currently Sofascore plus WhoScored; football-data.io is not automatically billed.

`data/reference/fixture_schedule_history_2627.csv` retains reconciliation decisions,
old/proposed kickoff/status/period, source evidence and timestamps. It is append-only
in content, replaced atomically on disk. Decisions are not proof of model promotion:
the batch report's `foundation_promoted` flag records whether all eligible gates
passed and the accepted foundation was applied. A blocked batch preserves the
last-known-good model while retaining its decision history. Repeated identical
decisions do not append duplicate events.

`data/quality/season_2627/schedule_sync_latest.json` is the dependency report.
During multi-product application it is `UPDATING`, so interrupted applications
cannot authorize acquisition. Re-running sync completes the products idempotently.

## Historical migration

The same reconciliation path handles existing GW2/GW4/GW5 discrepancies. There are
no match-specific acceptance overrides. Existing raw payloads supply evidence;
qualified refreshed schedules must confirm changes. Detection time is migration
time, not a fabricated historical timestamp. Provider retrieval times are left
unknown when the retained payload has no reliable acquisition provenance.

Understat keeps match ID plus match-side team attribution. Advanced products use
canonical Fantrax periods; core weekly normalization uses canonical accepted
kickoffs against the same league windows. Provider gameweek is not a scoring period
and no longer limits incremental Understat acquisition.
