# Independent verification adapter — phase 1

Opt-in only. This module is not connected to either production application or a scheduler.
It takes an exact local Git commit, approved replacement scope, separate reviewed test bundle,
and a locally installed rootless Podman runner with a preloaded immutable image.
It archives the commit twice, checks replacement hashes, and runs the trusted regression
against the baseline and candidate, followed by the full suite. A successful baseline
reproduction requires exit 1; a successful candidate requires exit 0. Infrastructure exits
do not qualify. Test code and expected failure classification require independent review.
It returns an evidence fingerprint, not a signed external attestation or proof against
malicious code. Do not mount secrets or private logs. Use a dedicated, secrets-free host,
trusted image with no volumes or credentials, reviewed external checks, and independently
enforced network/resource policies. No image downloads or paid calls are made by this code.

Example wiring: use make_verifier(..., result_type=repair_engine.Verification) as the
verifier argument to engineering_service.run_incident. Keep the provider and sandbox
isolated. The caller must configure trusted test entrypoints and the project-local clone.
Do not enable the live model or sandbox until free entitlement and the actual sandbox
isolation have been independently verified.

Local evidence: seven tests passed against these exact source/test blobs, including real
Git archive and source-hash checks with a simulated runner. No Podman runtime is installed
in the test workspace; actual container execution, trusted project-specific tests, and
end-to-end live repair acceptance remain pending. No production deployment, Telegram,
Neon or cron changes. Existing drafts remain drafts.
