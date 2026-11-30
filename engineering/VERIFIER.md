# Independent verification adapter — phase 1

Opt-in only. This module is not connected to either production application or a scheduler.
It takes an exact local Git commit, approved replacement scope, separate reviewed test bundle,
and a locally installed rootless Podman runner with a preloaded immutable image.
It archives the commit twice, checks replacement hashes, and runs the trusted regression
against the baseline and candidate, followed by the full suite. A successful baseline
reproduction requires the defect-specific exit 42; a successful candidate requires exit 0. Generic exit 1 does not qualify. Infrastructure exits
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

Local acceptance: 11/11 verifier tests passed against identical Git blob hashes in the test workspace, including four new acceptance cases. A trusted synthetic arithmetic defect was reproduced (42), repaired (0), and passed the trusted suite (0) in real local subprocesses on disposable Git snapshots. Generic failure exits are rejected; Git export-ignore and export-subst are rejected by full tree/blob comparison before execution. These subprocesses are test fixtures, not a security sandbox. Podman and Docker are unavailable here; real rootless container isolation, live model proposals, project-specific tests and end-to-end production acceptance remain pending. No production changes or paid API calls. Both PRs remain drafts.

Phase 3 rootless acceptance gate: the dedicated CI job uses a public Python fixture image, records its local content ID, and executes only fixed synthetic arithmetic code. It checks non-root identity, absence of host sentinel, no non-loopback network interfaces, no effective capabilities, no-new-privileges, and read-only source/check mounts before the baseline and candidate checks. Failure to provision rootless Podman or pass isolation is a hard failure, not a skip in that job. The fixture image is resolved at run time; it is not an independently approved production image. This job does not run generated code or confirm the live model entitlement. Production activation remains forbidden.

Rootless fixture repair: use Podman's keep-id user namespace with the invoking non-root UID/GID so bind-mounted read-only files have the expected identity. Ignore image-declared volumes. Fixed public fixture tests inspect actual network interfaces and print exit codes plus at most 2048 bytes of stderr on failure; the real verifier still discards output. These are compatibility and diagnostic changes, not a verified root-cause conclusion until the exact-head run passes. No isolation check is removed.

CI host repair: the diagnostic run reported exit 126, missing delegated CPU controller. On the disposable hosted VM only, configure runtime delegation and run the rootless fixture in a delegated user scope. The fixture also verifies the actual CPU, memory and PID ceilings; an unavailable controller or limit remains a hard failure. Based on upstream Podman troubleshooting (https://github.com/podman-container-tools/podman/blob/main/troubleshooting.md). No production host change.
