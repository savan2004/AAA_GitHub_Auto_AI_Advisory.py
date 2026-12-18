import json
import unittest
from groq_engineering_provider import make_provider, MODEL, URL

KEY = "synthetic-test-key"
def answer(text="{}", finish="stop"):
    return 200,json.dumps({"choices":[{"finish_reason":finish,
                 "message":{"content":text}}]}).encode()

class ProviderTests(unittest.TestCase):
    def factory(self, transport, reserve=lambda:True, **kw):
        opts = dict(free_confirmed=True,context_approved=True,reserve=reserve,
                    transport=transport)
        opts.update(kw)
        return make_provider(KEY,**opts)

    def test_explicit_gates(self):
        for k in ("free_confirmed","context_approved"):
            with self.assertRaises(ValueError):
                self.factory(lambda r:answer(),**{k:False})

    def test_one_call_and_fixed_endpoint(self):
        calls=[]
        def send(req):
            calls.append(req)
            return answer()
        self.assertEqual(self.factory(send)({"code":"CI_TEST_FAILED"}),"{}")
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0].full_url,URL)
        body=json.loads(calls[0].data)
        self.assertEqual(body["model"],MODEL)
        self.assertNotIn("tools",body)
        self.assertNotIn(KEY,calls[0].data.decode())

    def test_quota_and_secret_gate(self):
        calls=[]
        def send(req):
            calls.append(req)
            return answer()
        with self.assertRaises(ValueError):
            self.factory(send,reserve=lambda:False)({})
        with self.assertRaises(ValueError):
            self.factory(send)({"private":KEY})
        self.assertEqual(calls,[])

    def test_incomplete_or_secret_response(self):
        for result in (answer(finish="length"),answer(text=KEY),(429,b"{}"),(200,b"bad")):
            calls=[]
            def send(req):
                calls.append(req)
                return result
            with self.assertRaisesRegex(RuntimeError,"engineering provider unavailable"):
                self.factory(send)({})
            self.assertEqual(len(calls),1)

if __name__ == "__main__":
    unittest.main()
