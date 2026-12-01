import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from recovery_queue_v4 import RecoveryQueue, recover_one, parse_leads

DAY = '2026-11-27'
URL = 'https://nsearchives.nseindia.com/content/filing.pdf'
RECEIPT = 'a'*64


def bank(project='MSK'):
    return {'project':project,'session':DAY,'items':[
        {'symbol':'VAML','isin':'INE1CDF01017','dataset':'corporate_action','period':DAY,'publish_allowed':False}]}


class QueueTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path=Path(d.name)/'recovery.sqlite'
        self.q=RecoveryQueue(self.path,'MSK')

    def test_dedup_and_persistent_attempt_cap(self):
        self.q.ingest(bank()); self.q.ingest(bank())
        self.assertEqual(len(self.q.pending(DAY)),1)
        self.assertIsNotNone(self.q.reserve(DAY))
        q=RecoveryQueue(self.path,'MSK'); q.ingest(bank())
        self.assertIsNotNone(q.reserve(DAY)); self.assertIsNone(q.reserve(DAY))
        self.assertFalse(q.pending(DAY)[0]['publish_allowed'])

    def test_concurrent_cap(self):
        self.q.ingest(bank())
        with ThreadPoolExecutor(max_workers=5) as pool:
            result=list(pool.map(lambda _:self.q.reserve(DAY),range(10)))
        self.assertEqual(sum(x is not None for x in result),2)

    def test_project_isolation(self):
        self.q.ingest(bank()); other=RecoveryQueue(self.path,'AiAutoUpdate')
        with self.assertRaises(ValueError): other.ingest(bank())
        self.assertEqual(other.pending(DAY),[])
        b=bank('AiAutoUpdate'); b['items'][0].pop('period'); b['items'][0]['session']=DAY
        other.ingest(b); self.assertNotEqual(other.pending(DAY)[0]['id'],self.q.pending(DAY)[0]['id'])

    def test_known_source_before_ai(self):
        self.q.ingest(bank())
        result=recover_one(self.q,DAY,retrieve=lambda t:{'source_urls':[URL]},verify=lambda t,u:RECEIPT,
            discover=lambda t:self.fail('AI not needed'),free_confirmed=True,reserve_ai=lambda:True)
        self.assertEqual(result,'SOURCE_REVIEWED'); self.assertEqual(self.q.pending(DAY)[0]['receipt'],RECEIPT)
        self.assertFalse(self.q.pending(DAY)[0]['publish_allowed']); self.assertIsNone(self.q.reserve(DAY))

    def test_ai_only_with_budget_and_independent_review(self):
        self.q.ingest(bank()); calls=[]
        def discover(t): calls.append(t); return {'source_urls':[URL]}
        opts=dict(retrieve=lambda t:{'source_urls':[]},verify=lambda t,u:None,discover=discover,reserve_ai=lambda:True)
        self.assertEqual(recover_one(self.q,DAY,**opts),'PENDING_EVIDENCE'); self.assertEqual(calls,[])
        self.assertEqual(recover_one(self.q,DAY,free_confirmed=True,**opts),'PENDING_EVIDENCE')
        self.assertEqual(len(calls),1); self.assertIsNone(self.q.pending(DAY)[0]['receipt'])

    def test_reject_non_source_payloads(self):
        for item in ({'source_urls':[URL],'price':1},{'source_urls':['https://nsearchives.nseindia.com.evil.test/x']},
                     {'source_urls':['http://www.nseindia.com/x']},{'source_urls':[URL+'?q=x']}):
            self.assertEqual(parse_leads(item),())

    def test_invalid_period_or_publish_flag(self):
        for field,value in [('period','2026-11-26'),('publish_allowed',True),('isin','WRONG')]:
            b=bank(); b['items'][0][field]=value
            with self.assertRaises(ValueError): self.q.ingest(b)
        self.assertEqual(self.q.pending(DAY),[])

    def test_prioritizes_real_misses_over_unattempted(self):
        b=bank(); b['items'][0]['dataset']='independent_daily_ohlcv'; b['items'][0]['reason']='secondary_check_not_attempted'
        b['items'].append({'symbol':'VEDL','isin':'INE205A01025','dataset':'corporate_action','period':DAY,'publish_allowed':False})
        self.q.ingest(b); self.assertEqual(self.q.reserve(DAY)['symbol'],'VEDL')

if __name__=='__main__': unittest.main()
