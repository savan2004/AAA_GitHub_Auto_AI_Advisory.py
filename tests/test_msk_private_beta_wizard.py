"""Exercise actual Telegram form handlers without a network connection."""
import ast
import copy
import io
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from test_portfolio_builder_form import TREE, UID, harness

ENV={"MSK_BUILDER_V2_PREVIEW_ENABLED":"1","MSK_BUILDER_V2_PREVIEW_USER_ID":str(UID)}


class BetaWizardTests(unittest.TestCase):
    def test_owner_three_steps_and_duplicate_callback(self):
        ns,sent,submitted,answers,msg,click,clock=harness()
        for name in ("portfolio_builder_private_beta","send_private_builder_beta"):
            node=copy.deepcopy(next(x for x in TREE.body if isinstance(x,ast.FunctionDef) and x.name==name))
            node.decorator_list=[]
            exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),"<beta>","exec"),ns)
        ns["_portfolio_doctor_slots"]=threading.BoundedSemaphore(1)
        ns["executor"]=SimpleNamespace(submit=lambda fn:fn())
        with patch.dict(os.environ,ENV),patch("msk_ai_builder_telegram.deliver_preview",
                    return_value=SimpleNamespace(message_id=1)) as send:
            ns["portfolio_builder_private_beta"](msg("/builder_v2_preview"))
            self.assertIn("Step 1/3",sent[-1][1])
            token=ns["_builder_form"][UID]["token"]
            ns["portfolio_builder_form_text"](msg("1000000"),"1000000")
            self.assertIn("Step 2/3",sent[-1][1])
            ns["portfolio_builder_option"](click("builder|risk|medium|"+token),"risk|medium|"+token)
            self.assertIn("Step 3/3",sent[-1][1])
            ns["portfolio_builder_option"](click("builder|horizon|36|"+token),"horizon|36|"+token)
            ns["portfolio_builder_option"](click("builder|horizon|36|"+token),"horizon|36|"+token)
            send.assert_called_once_with(ns["bot"],UID,1000000,"medium",36)
        self.assertFalse(submitted)
        self.assertFalse(ns["_builder_form"])
        self.assertFalse(ns["_portfolio_doctor_running"])

    def test_preview_cancels_doctor_and_audit_sessions(self):
        ns, sent, submitted, _, msg, _, clock = harness()
        node = copy.deepcopy(next(x for x in TREE.body
                                  if isinstance(x, ast.FunctionDef)
                                  and x.name == "portfolio_builder_private_beta"))
        node.decorator_list = []
        exec(compile(ast.fix_missing_locations(
            ast.Module(body=[node], type_ignores=[])), "<beta>", "exec"), ns)
        ns["_portfolio_doctor_waiting"][UID] = clock.t + 180
        ns["_portfolio_audit_mode"][UID] = clock.t + 180
        with patch.dict(os.environ, ENV):
            ns["portfolio_builder_private_beta"](msg("/builder_v2_preview"))
        self.assertEqual(ns["_portfolio_doctor_waiting"], {})
        self.assertEqual(ns["_portfolio_audit_mode"], {})
        self.assertEqual(ns["_builder_form"][UID]["mode"], "private_beta")
        self.assertEqual(ns["_builder_form"][UID]["step"], "amount")
        self.assertIn("Step 1/3", sent[-1][1])
        self.assertEqual(submitted, [])


    def test_main_menu_all_36_profiles_real_pdf_single_protected_send(self):
        from pypdf import PdfReader
        from msk_ai_builder_beta import beta_model
        from msk_ai_builder_profile import ResearchProfile
        from decimal import Decimal
        with patch.dict(os.environ,ENV,clear=True), \
             patch("msk_ai_builder_automatic.automatic_available",return_value=False):
            for capital in (1000000,5000000,10000000):
                for risk in ("low","medium","high"):
                    for horizon in ("6","18","36","60"):
                        with self.subTest(capital=capital,risk=risk,horizon=horizon):
                            ns,sent,_,answers,msg,click,clock=harness()
                            node=copy.deepcopy(next(x for x in TREE.body if isinstance(x,ast.FunctionDef)
                                                     and x.name=="send_private_builder_beta"))
                            node.decorator_list=[]
                            exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),"<beta>","exec"),ns)
                            ns["_portfolio_doctor_slots"]=threading.BoundedSemaphore(1)
                            ns["executor"]=SimpleNamespace(submit=lambda fn:fn())
                            documents=[]
                            def send(uid,doc,**options):
                                self.assertEqual(uid,UID)
                                self.assertTrue(options["protect_content"])
                                self.assertIn("TEST MODE",options["caption"])
                                self.assertIn("Fictional",doc.name)
                                raw=doc.read()
                                self.assertLessEqual(len(raw),2*1024*1024)
                                pages=PdfReader(io.BytesIO(raw),strict=True).pages
                                self.assertEqual(len(pages),3)
                                self.assertTrue(all("FICTIONAL QA DEMO" in p.extract_text() and "TEST MODE" in p.extract_text()
                                                    and "/Annots" not in p for p in pages))
                                documents.append(raw)
                                return SimpleNamespace(message_id=7,document=SimpleNamespace(file_id="MOCK"))
                            ns["bot"].send_document=Mock(side_effect=send)
                            ns["portfolio_builder_button"](msg("🏗️ Portfolio Builder"))
                            token=ns["_builder_form"][UID]["token"]
                            ns["portfolio_builder_form_text"](msg(str(capital)),str(capital))
                            risk_data="risk|"+risk+"|"+token
                            horizon_data="horizon|"+horizon+"|"+token
                            ns["portfolio_builder_option"](click("builder|"+risk_data),risk_data)
                            ns["portfolio_builder_option"](click("builder|"+horizon_data),horizon_data)
                            ns["portfolio_builder_option"](click("builder|"+horizon_data),horizon_data)
                            self.assertEqual(len(documents),1)
                            self.assertEqual(ns["bot"].send_document.call_count,1)
                            self.assertFalse(ns["_builder_form"])
                            self.assertFalse(ns["_portfolio_doctor_running"])
                            profile=ResearchProfile(capital,risk,int(horizon))
                            plan,_=beta_model(profile)
                            self.assertEqual(plan.cash+sum(p.cost for p in plan.positions),Decimal(capital))
                            self.assertLessEqual(len(plan.positions),profile.max_stocks)
