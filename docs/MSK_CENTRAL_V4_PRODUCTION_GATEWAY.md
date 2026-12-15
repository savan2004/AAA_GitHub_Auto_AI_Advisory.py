# Central V4 next phase — durable daily source gateway

Status: candidate only; production flags, schedulers and Neon schema unchanged.
Base: #300 merged and deployed, #313 Stock Buzz quality repair preserved.

## Implemented in the current candidate

- `msk_central_admission_v4.py` adds a durable admission ledger with atomic
  roster-version commits, unique symbol/ISIN constraints, exact 500-core and
  200-extra limits, receipt metadata, and idempotent replay. It is still
  storage-injected and is not connected to production Neon by default.
- `msk_central_coverage_v4.py` produces separate daily, technical,
  fundamentals, corporate-action and intraday matched/missing counts. A
  historical `696/700` or `681/700` result therefore remains a visible gap,
  not a pass condition.
- The official archive parser now emits parser version and field-level
  provenance (session, symbol, series, ISIN and OHLCV fields); the PostgreSQL
  archive schema retains that provenance with the original bytes and digest.
- The security-master receipt now records byte size, parser version and the
  exact parsed fields, in addition to source URL, retrieval time and SHA-256.

These changes are covered by offline tests. They do not claim live NSE
acceptance, Neon capacity, or production migration.

This change provides an explicit, bounded PostgreSQL source archive store
and one read interface for Doctor, Builder, Research PDF, Smart Chart, Top 5,
Stocks Buzz, Scanner and Market Health. The exact original official bytes
are stored once per session, hashed, parsed against approved ISIN/series,
and reread without provider calls. Conflict or corruption withholds the bar.
The eight roles do not automatically switch production data paths.

## Release blockers (do not bypass)
- Verify actual official roster admission (500 regular, up to 200 requested
  extras); preserve approved overflow policy and persistent quota.
- Perform exact-session independently cross-checked live acceptance,
  measured database size/retention, safe writer ownership, and migration
  permissions. Eight retained session documents are the hot storage cap.
  Verify the destination and rehearse cold backup and restore before activation.
- Wire product-specific runtime gates behind independent default-off flags.
  Existing consumers retain their additional history, quality, trade and
  delivery rules. Market Health requires its own integration test.
- Coordinate #282 incremental verified history: do not duplicate its branch.
  Durable daily source evidence is not full independently verified history,
  fundamentals, corporate actions, or intraday data.
- Stocks Buzz 1000/800 contract must migrate to the central roster with
  explicit versioned cache and accurate denominators, not be silently capped.
- Check current real data gaps (696/700 exact daily and 681/700 technical
  per #300 shadow evidence); separate newly listed insufficient history
  from genuinely missing data. No fabricated SMA200 or guessed financials.
- No production connection, new paid infrastructure, Telegram sends, or
  AiAutoUpdate changes in this candidate. Release only with real evidence.

## Dec 2: three scheduled consumers connected at the official source boundary

- Stock Buzz is the sole archive writer (existing scheduled concurrency group).
- Market Health reads the same retained final cash archive for daily breadth.
- Sector Report and Buzz trailing recovery read it via the existing strict
  archive parser. Readers never issue an independent final cash download when
  the shared mode is enabled. Missing/invalid/conflicting source withholds.
- Explicit GitHub variable MSK_V4_SHARED_DAILY_ENABLED=1 is REQUIRED to activate
  the new route. Default unset leaves all current production jobs unchanged.
  Verify writer/reader timing, historical recovery dates, retention policy and
  production Neon capacity before setting it; eight-session cap is not a
  rolling retention policy. No customer portfolios or AiAutoUpdate involved.
- Raw original exchange files contain the entire exchange; retaining one
  source document does not admit every security. The legacy Buzz 1000/800
  scan is not changed to the 500/700 collection cap here. Its coherent
  versioned migration, shared full OHLCV history, index history, fundamentals
  and remaining product activation are still pending.

### Final acceptance controls

The scheduled Buzz writer runs at 17:00 IST with an 08:05 catch-up. Sector
Report is scheduled at 17:30 IST and Market Health at 18:15 IST. These are
configured times. Runs can start late. In enabled mode a reader requires the
exact completed session and withholds when the writer has not committed it.
A global PostgreSQL writer lease covers source acquisition and cold restore.
Historical requests on the writer process are read-only. A verified existing
cold copy can restore a missing hot entry without another provider download.

The independent `MSK_V4_ADMISSION_ENABLED=1` setting can prepare the public
admission registry at writer preflight. Only explicitly requested public equity
symbols in `MSK_V4_REQUESTED_PUBLIC_EXTRAS` can fill the 200 extra slots. The
registry reuses the existing core and extra admissions across restarts. This
does not change the Stocks Buzz cache or its existing public scan denominator.
Daily release evidence needs at least 496/500 or 695/700 exact independently
verified identities and OHLCV, plus the existing product-specific gates. The
audit reports actual counts and never treats exchange-row presence as a second
source. Both runtime settings remain disabled until approval.

## Portfolio Doctor durable archive option

The normal Doctor parent can opt in through `MSK_DOCTOR_V4_DURABLE_ENABLED=1`
and a dedicated TLS reader DSN in `MSK_DOCTOR_V4_PUBLIC_READER_URL`. Provision
the reader with SELECT on the public archive table and verify the scheduled
writer retains the exact current and previous completed session first. The
reader connection is read-only. The private worker receives temporary copies
of the two public documents and gets no database credentials. The parent
selects the sessions from the reviewed calendar without reading the upload.
The worker checks the archive hash and independently resolves issuer, ISIN,
series, session, OHLCV and prior close before the existing Doctor price gate.
Missing or invalid retained evidence is withheld in durable mode.

Before activation, verify the current and previous session on a fresh worker,
reconcile independent market data, and run the Doctor and PostgreSQL suites.
The public archive storage lifecycle and the other consumer release gates
above still apply.

Local public acceptance on 4 December used the completed 3 December session.
All three EOD sample bars and all ten incremental sample histories passed
via official NSE recovery with verified prior overlap. Raw Yahoo parity
certified zero in each sample. A standalone Doctor subprocess consumed retained
archives for 2 and 3 December, then produced a 15-page PDF whose ten synthetic
holdings reconciled with the official closing prices. Six disposable
PostgreSQL gateway tests passed. These runs used public test instruments only.

## Archive maintenance

The writer keeps up to eight hot archives. An explicit maintenance run can
free a slot only after restoring the original from an independent cold copy.
For existing databases, the authorized schema owner first runs
`PostgresArchiveStore.enable_archival()`. The maintenance caller passes
the restored `SourceArchive` to `prune_archived`; the method checks its
session, digest, source URL and observation date against the original record.
It protects the newest four usable archives, even across a missed run.
Archived sessions retain their metadata and conflict state and are withheld
by hot readers. A replay cannot refill the slot, and a different digest
still records a conflict. Schedule or provision the cold-copy and restore
process separately before public activation.

## Archive capacity and recovery

An existing writer schema can run `PostgresArchiveStore.enable_archival()`
as an explicit maintenance migration. An operator restores an independent
cold copy and passes the validated `SourceArchive` to `prune_archived`.
The store verifies the original digest, session, source URL and observation
date before freeing a hot slot. It protects the newest four usable sessions,
including when a scheduled write was missed.

Archived sessions retain immutable provenance and conflict records. Readers
withhold archived, conflicted or invalid rows. Scheduled writers only fetch
when the session has no stored record. The production cold-store destination,
maintenance schedule and writer-before-reader verification remain release gates.

## Dec 4 archive release rehearsal

The three actual scheduled producer entrypoints now require exact-session V4
archive readiness before any scan, legacy snapshot reuse, calculation or
publication when enabled. Buzz is the designated writer, nominal 17:00 IST;
Sector 17:30 and Market Health 18:15 read only. Cron timing is not guaranteed;
if the writer is delayed/missed, the readers fail closed. Default off remains.

The cold directory implementation atomically writes an immutable copy, fsyncs,
reopens and validates exact bytes/digest/metadata. Explicit maintenance can
prune only after verified restore. Disposable PostgreSQL tests exercise the
hot cap, missed writer, cold restoration and rehydration into a clean table.
The real-source replay uses the official Dec 3 archive (no production writes).
Actual production cold destination, scheduler observation and delivery remain
unverified.
Do not set the enable flag until those and 500/700 admission are accepted.

## Automatic PostgreSQL cold retention

On the scheduled Buzz writer only, set `MSK_V4_COLD_ENABLED=1` and provide
`MSK_V4_COLD_DATABASE_URL` for a separate database on existing free-tier
infrastructure. Leave the flag unset until capacity and grants are verified.
The writer backs up the latest completed source after collection, verifies
the SHA-256 and exact metadata from durable storage, and releases an older
hot slot only after restoring its original from cold storage. Readers keep
their existing read-only hot path. Backup failure withholds writer readiness.

The hot store retains at most eight payloads and the cold store at most
sixteen. At four million bytes per file, the combined logical payload cap is
96 million bytes. Database overhead, WAL and unused physical pages are
separate. Cold retention expires older payloads, protecting the four newest
SHA-valid sessions even when newer files are corrupt. The hot ledger retains
source identity and conflict metadata after payload expiration. No production
database or additional infrastructure has been provisioned by this change.

For recovery, `PostgresColdArchive.restore(session)` returns the original
verified bytes and metadata. A clean hot store can accept that object through
its normal `retain` method. A missing, expired or corrupt cold copy cannot
certify a restore. Keep an independent longer-term export if retention of
every original beyond the rolling window is required.

In a local PostgreSQL service stop/start rehearsal, the 3 December NSE archive
restored from the separate cold database and rehydrated an empty hot table.
The before/after original was 208,329 bytes with 2,792 accepted rows and
SHA-256 `934552530dacbcbd0eda9609d648ddf0f06ca9f3ea6d52bfbf60b44a8647867a`.

## Persistent public stock admission candidate

A dedicated PostgreSQL admission table uses unique slot (1..700), symbol and
ISIN constraints plus one transaction-scoped quota lock. It seeds the existing
reviewed 500-core selection from official component rosters, explicitly records
any transitional 501st member, and allows only individually requested verified
public EQ identities from the official security master as extras. Restarts and
concurrent callers share the same quota. No silent roster replacement or
retirement; revisions require reviewed migration. The real-source roster replay
and concurrent capacity tests use disposable PostgreSQL only.

The new store is not connected to production collection or private portfolios.
The 1000-stock legacy Buzz contract remains unchanged; migrate its output,
snapshot namespace and coverage gates together after approval. #282 remains
separate, scoped to verified SBIN and DLF history reuse. No production activation.

## Production storage preparation — 4 December

On the existing free-plan MSK Index Overnight Research project, created the
empty hot archive table and a separate logical database `msk_v4_archive_cold`
with the cold archive table, using the existing research database owner.
No new project, compute, stock data, portfolio access or consumer activation.
Both tables were read back via Neon. Logical database separation protects
against hot-table loss only; it is not an independent project-loss backup.

To use this destination without copying credentials, explicitly configure
repository variable `MSK_V4_COLD_DATABASE_NAME=msk_v4_archive_cold` and use the
existing protected research DSN. Alternatively configure a separately
approved cold database secret; the two options are mutually exclusive.
Keep both enable flags OFF until acceptance. The scheduled writer now commits
and independently reads back the exact cold copy before retaining new hot
bytes, and applies the cold policy to historical recovery too.

Next release gate: authorized real completed-session write and restore on
these actual databases, actual scheduled writer/readers, 500/700 runtime
migration and delivery. The GitHub connector cannot configure repository
secrets or variables. No flags changed. An independent longer-term backup
is still required for project-level disaster recovery.


## Scheduled reader isolation — final release gate

Market Health and Sector Report archive reads use the separate repository
secret `MSK_V4_ARCHIVE_READER_URL` (the existing restricted
`msk_v4_archive_reader` login for the same research Neon database).
The ordinary research DSN remains necessary for writing each product's own
snapshot, but is never used as a fallback for shared archive reads in reader
mode. The reader must use TLS, the exact named role and same database/endpoint.
The existing disabled mode is unchanged. The writer and the two readers
emit full source digests in the producer-ready evidence for exact-session
comparison. These are logs, not proof of a production run until observed.

Provision the repository secret outside source control, verify the approved
200 extra identities and writer preflight, and collect the three scheduled
run receipts on the same completed session before public activation.
Railway's Doctor-specific reader variable does not automatically configure
GitHub Actions. Never copy a credential into a commit, PR comment or log.


## Exact-session corroboration repair — 14 December

Candidate audit now uses fixed dated Yahoo windows (7 days then 31 days) instead of rolling five-day periods. The new authenticated Upstox V3 exact-ISIN daily route is candidate-only, EQ-only, and default off. Enable it only after confirming an existing approved zero-additional-cost market-data entitlement, with repository variable MSK_V4_UPSTOX_ENABLED=1 and protected secret MSK_V4_UPSTOX_ACCESS_TOKEN. Do not expose credentials or buy a subscription. It uses the official documented days/1 endpoint, caps response bytes and requests, stops on auth/rate rejection, and requires every OHLCV field to match the official final archive. It does not count TejHQ or repaired NSE rows as independent evidence. No token was provisioned, no new provider has been verified live, and the 496/500 and 695/700 release thresholds are unchanged. All production flags remain off until the full cohort, actual approved extra roster, same-session scheduled writer/readers, and live product receipts pass.
