import unittest
from msk_central_non_eq_roster_v4 import select_non_eq_roster
from hashlib import sha256
class TestRoster(unittest.TestCase):
    def run_select(self, rows):
        return select_non_eq_roster(['A','B'],get=lambda u,n: u.encode(),parse=lambda raw: rows[raw.decode()],urls=tuple(rows))
    def test_partial_not_union(self):
        a,b,d,u,logs=self.run_select({'one':({'A':'IA'},{'A':'BE'},[]),'two':({'B':'IB'},{'B':'RR'},[])})
        self.assertEqual((a,b,d,u),({'A':'IA'},{'A':'BE'},sha256(b'one').hexdigest(),'one'))
        self.assertEqual(logs[0]['withheld_symbols'],['B'])
    def test_full_after_partial(self):
        a,b,d,u,logs=self.run_select({'one':({'A':'IA'},{'A':'BE'},[]),'two':({'A':'IA','B':'IB'},{'A':'BE','B':'RR'},[])})
        self.assertEqual(a,{'A':'IA','B':'IB'});self.assertEqual(u,'two')
    def test_eq_never_admitted(self):
        a,b,d,u,logs=self.run_select({'one':({'A':'IA','B':'IB'},{'A':'EQ','B':'RR'},[])})
        self.assertEqual(a,{'B':'IB'});self.assertEqual(logs[0]['withheld_symbols'],['A'])
    def test_transport_failure(self):
        def get(u,n):
            raise OSError('offline')
        a,b,d,u,logs=select_non_eq_roster(['A','B'],get=get,parse=lambda r:None,urls=['one'])
        self.assertEqual((a,b,d,u),({},{},None,None));self.assertEqual(logs[0]['error_type'],'OSError')
if __name__=='__main__':unittest.main()
