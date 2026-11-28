"""Single opt-in entry point for the shared engineering library."""
from engineering_ledger import EngineeringLedger
from groq_engineering_provider import make_provider, default_transport
from repair_engine import repair, Result, is_sha, DIGEST
from shared_intelligence import diagnose

def run_incident(project, code, base, scope, incident, *, ledger, key,
                 verifier, free_confirmed=False, context_approved=False,
                 context="", transport=default_transport):
    """Return a review candidate only. No implicit credential lookup or activation."""
    triage = diagnose(project, code)
    if not triage.ai_candidate:
        return Result("BLOCKED",0,triage.status)
    if (not isinstance(ledger,EngineeringLedger) or ledger.project!=project
            or not is_sha(incident,DIGEST) or not callable(verifier)
            or free_confirmed is not True or context_approved is not True):
        return Result("BLOCKED",0,"engineering activation gate")
    try:
        records, evidence = ledger.solutions(code)
        provider = make_provider(key, free_confirmed=free_confirmed,
            context_approved=context_approved, reserve=lambda:ledger.reserve(incident),
            transport=transport)
    except Exception:
        return Result("BLOCKED",0,"engineering configuration unavailable")
    return repair(project,code,base,scope,provider=provider,verifier=verifier,
                  free_confirmed=free_confirmed,context_approved=context_approved,
                  context=context,records=records,trusted_evidence=evidence)
