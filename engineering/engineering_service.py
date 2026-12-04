"""Single opt-in entry point for the shared engineering library."""
from engineering_ledger import EngineeringLedger
from groq_engineering_provider import make_provider, default_transport
from repair_engine import repair, Result, is_sha, DIGEST, digest
from shared_intelligence import diagnose

def run_incident(project, code, base, scope, incident, *, ledger, key,
                 verifier, free_confirmed=False, context_approved=False,
                 context="", transport=default_transport, reviewed_repair=None):
    """Return a review candidate only. No implicit credential lookup or activation."""
    triage = diagnose(project, code)
    if not triage.ai_candidate:
        return Result("BLOCKED",0,triage.status)
    if (not isinstance(ledger,EngineeringLedger) or ledger.project!=project
            or not is_sha(incident,DIGEST) or not callable(verifier)
            ):
        return Result("BLOCKED",0,"engineering activation gate")
    try:
        records, evidence = ledger.solutions(code)
        if reviewed_repair is not None:
            from msk_reviewed_replay import replay_reviewed
            # The ledger must attest the exact local artifact, not just an
            # unrelated earlier evidence digest or a similarly named incident.
            if project!="msk" or code!="CI_TEST_FAILED" or not isinstance(reviewed_repair,dict):
                return Result("BLOCKED",0,"invalid local replay")
            recipe="reviewed-replay:"+digest(reviewed_repair)
            if not any(r.commit==base and r.evidence==reviewed_repair.get("evidence")
                       and r.recipe==recipe for r in records):
                return Result("BLOCKED",0,"local repair not independently admitted")
            return replay_reviewed(project,code,base,scope,record=reviewed_repair,
                                   trusted_evidence=evidence,verifier=verifier)
        if free_confirmed is not True or context_approved is not True:
            return Result("BLOCKED",0,"engineering activation gate")
        provider = make_provider(key, free_confirmed=free_confirmed,
            context_approved=context_approved, reserve=lambda:ledger.reserve(incident),
            transport=transport)
    except Exception:
        return Result("BLOCKED",0,"engineering configuration unavailable")
    return repair(project,code,base,scope,provider=provider,verifier=verifier,
                  free_confirmed=free_confirmed,context_approved=context_approved,
                  context=context,records=records,trusted_evidence=evidence)
