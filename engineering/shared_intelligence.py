"""Offline engineering triage. No network, subprocess, secrets or writes."""
from dataclasses import dataclass, asdict
import argparse
import json

VERSION = "0.1.0"
MAX_ATTEMPTS = 2

# Codes are explicit machine observations, never inferred from raw logs.
RULES = {
    "CI_STARTUP_FAILED": ("BLOCKED", ("inspect_runner_and_quota", "verify_job_started")),
    "CI_TEST_FAILED": ("INVESTIGATE", ("reproduce_failure", "inspect_dependencies", "propose_regression_test", "retest")),
    "DNS_FAILED": ("INVESTIGATE", ("verify_dns", "check_approved_alternate_source")),
    "DATA_MISSING": ("INVESTIGATE", ("verify_symbol_identity", "check_approved_source", "validate_completed_session")),
    "CORPORATE_ACTION_UNVERIFIED": ("INVESTIGATE", ("verify_issuer_identity", "check_official_action", "reconcile_price_basis")),
    "MEMORY_LOW": ("BLOCKED", ("measure_headroom", "profile_isolated_worker")),
    "QUOTA_EXHAUSTED": ("BLOCKED", ("verify_quota", "wait_for_free_capacity")),
    "DELIVERY_UNKNOWN": ("BLOCKED", ("reconcile_receipt_read_only", "inspect_channel_evidence")),
    "DELIVERY_ACCEPTED_NOT_STORED": ("BLOCKED", ("reconcile_receipt_read_only", "preserve_message_id")),
}

@dataclass(frozen=True)
class Diagnosis:
    version: str
    project: str
    code: str
    status: str
    actions: tuple
    ai_candidate: bool
    automatic_mutation: bool = False

def diagnose(project, code, attempts=0):
    """Return investigation instructions, not a repair or verification claim."""
    if project not in ("msk", "aiautoupdate"):
        raise ValueError("unknown project")
    if type(attempts) is not int or not 0 <= attempts <= MAX_ATTEMPTS:
        raise ValueError("attempts outside permitted budget")
    if not isinstance(code, str):
        raise ValueError("code must be text")
    if code not in RULES:
        return Diagnosis(VERSION, project, "UNKNOWN", "BLOCKED",
                         ("collect_structured_evidence",), False)
    status, actions = RULES[code]
    if attempts == MAX_ATTEMPTS and status == "INVESTIGATE":
        status, actions = "BLOCKED", ("preserve_evidence", "review_retry_budget")
    return Diagnosis(VERSION, project, code, status, actions,
                     status == "INVESTIGATE")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", choices=("msk", "aiautoupdate"), required=True)
    parser.add_argument("--code", required=True)
    parser.add_argument("--attempts", type=int, default=0)
    args = parser.parse_args()
    try:
        result = diagnose(args.project, args.code, args.attempts)
    except ValueError:
        parser.error("invalid engineering event")
    print(json.dumps(asdict(result), sort_keys=True))

if __name__ == "__main__":
    main()
