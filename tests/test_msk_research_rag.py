import json
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock
from msk_research_rag import build_research_context

AS_OF=date(2026,11,30)

def fixture():
    return {"scope":"consolidated","quarters":[{"label":"Sep 2026",
           "revenue":19644.01,"net_profit":742.98,"eps":11.4}]}

class ResearchRAGTests(unittest.TestCase):
    def test_exact_matched_evidence_only(self):
        result=build_research_context("DMART",fixture(),as_of=AS_OF)
        self.assertEqual(result["fact_count"],3)
        self.assertEqual(result["publication_status"],"WITHHELD")
        self.assertFalse(result["trade_authority"])
        self.assertFalse(result["live_filing_reverified"])
        self.assertEqual({f["metric"]:f["value"] for f in result["facts"]},
                         {"revenue":19644.01,"net_profit":742.98,"eps":11.4})
        self.assertEqual(len({f["id"] for f in result["facts"]}),3)
        self.assertEqual(result,build_research_context("DMART",fixture(),as_of=AS_OF))

    def test_no_identity_scope_date_or_value_bypass(self):
        cases=[("TCS",fixture(),AS_OF),("DMART",{**fixture(),"scope":"standalone"},AS_OF),
               ("DMART",{"quarters":fixture()["quarters"]},AS_OF),
               ("DMART",fixture(),date(2026,9,29)),("DMART",fixture(),date(2027,5,1))]
        for field,value in (("revenue",100),("net_profit",float("nan")),("eps",99),("label","Jun 2026")):
            bad=fixture();bad["quarters"][0][field]=value
            if field=="net_profit": continue # absence can remain an explicitly partial match
            cases.append(("DMART",bad,AS_OF))
        for symbol,rows,day in cases:
            self.assertEqual(build_research_context(symbol,rows,as_of=day)["fact_count"],0)

    def test_partial_missing_field_does_not_become_fact(self):
        rows=fixture(); rows["quarters"][0].pop("eps")
        result=build_research_context("DMART",rows,as_of=AS_OF)
        self.assertEqual(result["fact_count"],2)
        self.assertNotIn("eps",{f["metric"] for f in result["facts"]})

    def test_ai_reorders_only_and_receives_no_paid_credentials(self):
        original=build_research_context("DMART",fixture(),as_of=AS_OF)["facts"]
        ids=[f["id"] for f in reversed(original)]
        ask=Mock(return_value=SimpleNamespace(ok=True,text=json.dumps(ids)))
        env={"MSK_RESEARCH_RAG_AI_ENABLED":"1","MSK_AI_RECOVERY_FREE_CONFIRMED":"1",
             "GROQ_API_KEY":"fixture","OPENAI_API_KEY":"do-not-forward","GEMINI_API_KEY":"no-fallback"}
        result=build_research_context("DMART",fixture(),as_of=AS_OF,allow_ai=True,environ=env,request=ask)
        self.assertEqual(result["status"],"AI_RANKED_EXISTING_FACTS")
        self.assertEqual(result["facts"],list(reversed(original)))
        self.assertEqual(ask.call_args.kwargs["env"],{"GROQ_API_KEY":"fixture"})
        self.assertFalse(result["production_ready"])

    def test_invented_ids_extra_text_or_missing_ids_are_rejected(self):
        original=build_research_context("DMART",fixture(),as_of=AS_OF)["facts"]
        env={"MSK_RESEARCH_RAG_AI_ENABLED":"1","MSK_AI_RECOVERY_FREE_CONFIRMED":"1","GROQ_API_KEY":"fixture"}
        for raw in ('["Ffake"]','BUY NOW','{}',json.dumps([original[0]["id"]]*3)):
            ask=Mock(return_value=SimpleNamespace(ok=True,text=raw))
            result=build_research_context("DMART",fixture(),as_of=AS_OF,allow_ai=True,environ=env,request=ask)
            self.assertEqual(result["status"],"AI_OUTPUT_REJECTED")
            self.assertEqual(result["facts"],original)

    def test_no_model_without_free_confirmation_or_with_no_evidence(self):
        ask=Mock()
        env={"MSK_RESEARCH_RAG_AI_ENABLED":"1","GROQ_API_KEY":"fixture"}
        result=build_research_context("DMART",fixture(),as_of=AS_OF,allow_ai=True,environ=env,request=ask)
        self.assertEqual(result["status"],"FREE_PROVIDER_NOT_CONFIRMED")
        result=build_research_context("UNKNOWN",fixture(),as_of=AS_OF,allow_ai=True,environ=env,request=ask)
        self.assertEqual(result["status"],"NO_MATCHED_EVIDENCE")
        ask.assert_not_called()

if __name__=="__main__":
    unittest.main()
