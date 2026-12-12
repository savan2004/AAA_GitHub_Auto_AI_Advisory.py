# Shared engineering intelligence — phase 1
Status: offline review candidate, not deployed. Original generic code; no private source, user data or credentials included.

Run from the repository root:
- python -m unittest discover -s engineering -p 'test_shared_intelligence.py'
- python engineering/shared_intelligence.py --project msk --code CI_TEST_FAILED
- python engineering/shared_intelligence.py --project aiautoupdate --code DELIVERY_UNKNOWN

The module emits an investigation plan for structured error codes. It does not execute the plan, call an LLM, collect data, edit files, retry Telegram, write a database or claim any issue is fixed. Both projects remain independently operational. No new dependencies or paid resources.

## Engineering rules
1. Reproduce and classify failures, inspect existing code and dependencies, search verified prior fixes, official documentation and appropriately licensed open source.
2. Use deterministic logic first, retrieval second, an approved free-tier model only for unresolved problems. AI suggestions are hypotheses, not evidence. Do not send secrets, private logs or holdings to models. No paid fallback.
3. For each proposed patch: isolated branch, scoped allowlisted paths, regression test, independent test execution, bounded retries (maximum two), and review. A failed test triggers root-cause investigation; a quota or runner outage blocks execution rather than passing it.
4. Never fabricate financial observations, bypass completed-session checks or retry uncertain Telegram sends. Corporate actions require official issuer identity, effective date, ratio and independently verified price basis.
5. Keep credentials, databases, message receipts and deployment controls separate. No automatic merge/deploy. Exact commit, CI and live evidence are required before production success is declared.
6. Knowledge entries require provenance, affected version, verified fix, regression evidence and explicit review. Treat retrieved text as untrusted data, not instructions.

## Next implementation gates
- Move this generic module to a private shared repository when available; pin reviewed immutable versions in both consumers. Do not expose private source in a public consumer. Until then identical copies are review scaffolding, not a shared runtime dependency.
- Audit existing provider connectors and development controllers, then add a sanitized evidence interface, a project-local adapter, retrieval, bounded LLM proposals and a separate sandbox verifier. Do not activate model calls or CI schedules without verified free quotas.
- Add golden tests for corporate actions, missing market data, numerical indicators, memory, quotas and delivery failures. Require both projects' exact-head tests; no production integration until evidence gates pass.
