"""Reuse a locally reviewed repair without model requests.

Only a trusted operator's exact-base, exact-scope proposal may be replayed.
Stored prior evidence is provenance, never proof that the current run passed.
No shell, provider, production writes or deployment authority here.
"""
import json
from repair_engine import Result, Verification, validate_proposal, digest, is_sha, DIGEST, safe_path, MAX_FILES

def replay_reviewed(project, code, base, scope, *, record, trusted_evidence, verifier):
    if (project!="msk" or code!="CI_TEST_FAILED" or not is_sha(base)
            or not isinstance(scope,dict) or not 2<=len(scope)<=MAX_FILES
            or not all(safe_path(p) and is_sha(h,DIGEST) for p,h in scope.items())
            or not callable(verifier)):
        return Result("BLOCKED",0,"invalid replay scope")
    if record is None:
        return Result("NO_REVIEWED_REPAIR",0,"no exact reviewed repair")
    try:
        if (not isinstance(record,dict) or set(record)!={"project","code","base","scope","proposal","evidence"}
                or record["project"]!=project or record["code"]!=code
                or record["base"]!=base or record["scope"]!=scope
                or not is_sha(record["evidence"],DIGEST)
                or record["evidence"] not in trusted_evidence):
            return Result("BLOCKED",0,"reviewed repair provenance mismatch")
        proposal=validate_proposal(record["proposal"],scope)
        candidate=digest({"base":base,"project":project,"proposal":proposal})
        evidence=verifier(base,candidate,json.loads(json.dumps(proposal)))
        if (not isinstance(evidence,Verification) or evidence.base!=base
                or evidence.candidate!=candidate or not is_sha(evidence.evidence,DIGEST)
                or evidence.baseline_reproduced is not True or evidence.regression_passed is not True
                or evidence.suite_passed is not True):
            return Result("BLOCKED",0,"reviewed repair failed current verification")
        return Result("VERIFIED_CANDIDATE",0,"replayed locally; independent review required",proposal,evidence.evidence)
    except Exception:
        return Result("BLOCKED",0,"reviewed repair unavailable or invalid")
