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
  permissions. Eight retained session documents are a safety cap, not a
  long-term retention policy; reviewed pruning or archive migration needed.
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
