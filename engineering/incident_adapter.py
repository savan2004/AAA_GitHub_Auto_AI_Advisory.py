"""Read-only incident preparation; no model calls or production mutations."""
from dataclasses import dataclass
import hashlib
import json
import re

PROJECTS = ("msk", "aiautoupdate")
HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
COMMON = {
    ("ci", "CI_STARTUP_FAILED"): ("CI_STARTUP_FAILED", "BLOCKED"),
    ("ci", "CI_TEST_FAILED"): ("CI_TEST_FAILED", "REPAIR_REVIEW"),
    ("network", "DNS_FAILED"): ("DNS_FAILED", "INVESTIGATE"),
    ("database", "QUOTA_EXHAUSTED"): ("QUOTA_EXHAUSTED", "BLOCKED"),
    ("telegram", "DELIVERY_UNKNOWN"): ("DELIVERY_UNKNOWN", "BLOCKED"),
    ("telegram", "DELIVERY_ACCEPTED_NOT_STORED"): ("DELIVERY_ACCEPTED_NOT_STORED", "BLOCKED"),
}
ALLOWED = {"CI_STARTUP_FAILED", "CI_TEST_FAILED", "DNS_FAILED", "DATA_MISSING",
           "CORPORATE_ACTION_UNVERIFIED", "MEMORY_LOW", "QUOTA_EXHAUSTED",
           "DELIVERY_UNKNOWN", "DELIVERY_ACCEPTED_NOT_STORED"}

@dataclass(frozen=True)
class Incident:
    project: str
    base: str
    code: str
    disposition: str
    incident: str
    reviewed_solution_count: int = 0


def prepare(event, *, project, aliases, ledger=None):
    """Only exact structured codes from a trusted project-local event producer.

    incident_key is a stable opaque digest assigned by that producer, not a
    raw log or user identifier. The base commit is deliberately excluded from
    the budget fingerprint so a new repair commit cannot reset the quota.
    """
    if project not in PROJECTS or not isinstance(event, dict) or set(event) != {
            "project", "component", "code", "base", "incident_key"}:
        raise ValueError("invalid incident envelope")
    if (event["project"] != project or not all(isinstance(v, str) for v in event.values())
            or not HEX40.fullmatch(event["base"]) or not HEX64.fullmatch(event["incident_key"])
            or len(event["component"]) > 80 or len(event["code"]) > 100):
        raise ValueError("invalid incident evidence")
    key = (event["component"], event["code"])
    code, disposition = COMMON.get(key, aliases.get(key, ("UNKNOWN", "BLOCKED")))
    if code not in ALLOWED and code not in ("UNKNOWN", "NO_ACTION", "PROVIDER_UNAVAILABLE"):
        raise ValueError("invalid normalized code")
    # Only a verified CI test failure is eligible for a source repair proposal.
    if disposition == "REPAIR_REVIEW" and (code != "CI_TEST_FAILED" or key != ("ci", "CI_TEST_FAILED")):
        raise ValueError("invalid repair eligibility")
    fingerprint = hashlib.sha256(json.dumps([project, key[0], code, event["incident_key"]],
                                           separators=(",", ":")).encode()).hexdigest()
    count = 0
    if ledger is not None:
        if ledger.project != project:
            raise ValueError("cross-project ledger")
        if code in ALLOWED:
            records, evidence = ledger.solutions(code)
            count = sum(1 for r in records if r.project == project and r.code == code and r.evidence in evidence)
    return Incident(project, event["base"], code, disposition, fingerprint, min(count, 3))


def propose(incident, *, run, approved=False, **kwargs):
    """Explicit review only; all other events stay in read-only triage."""
    if (not isinstance(incident, Incident) or incident.code != "CI_TEST_FAILED"
            or incident.disposition != "REPAIR_REVIEW" or approved is not True or not callable(run)):
        return None
    return run(incident.project, incident.code, incident.base, incident=incident.incident, **kwargs)
