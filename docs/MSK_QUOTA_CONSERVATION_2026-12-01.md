# MSK quota conservation (2026-12-01)

Routine work: 08:00–18:00 Asia/Kolkata. Customer-requested commands stay available outside the routine window. Never bypass completed-session or financial-evidence checks.

Phase A: daily breadth 17:00, Smart Chart 17:30, PDF pre-generation manual only. No real collection on push; retain pull-request offline tests and manual dispatch. Existing collectors may finish or fail later if GitHub delays the run; strict actual wall-clock termination is a separate integration task. Earlier EOD collection must fail closed if the verified candle is unavailable.

Next: split mixed Top 5 collector into daily incremental OHLC and weekly verified fundamental cache (one run, second only for missing/new issuer evidence); verify readiness before retiring overnight fallback. Cache reuse must retain source date and issuer identity. No production portfolio, database schema, credentials or delivery changes. No blind retry. No paid quota.
