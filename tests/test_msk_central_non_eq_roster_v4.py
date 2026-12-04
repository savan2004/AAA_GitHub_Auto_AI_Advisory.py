import unittest
from msk_central_non_eq_roster_v4 import select_non_eq_roster, current_non_eq_sample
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
    def test_current_sample_includes_all_non_eq_and_excludes_eq(self):
        rows=({'A':'IA','B':'IB','C':'IC'},{'A':'BE','B':'EQ','C':'RR'},[])
        symbols,url,raw=current_non_eq_sample(get=lambda u,n:b'roster',parse=lambda r:rows,urls=['one'])
        self.assertEqual(symbols,('A','C'));self.assertEqual(raw,b'roster')
    def test_current_sample_never_truncates_oversize(self):
        symbols={str(i):str(i) for i in range(11)}
        with self.assertRaises(ValueError):
            current_non_eq_sample(get=lambda u,n:b'roster',parse=lambda r:(symbols,{s:'BE' for s in symbols},[]),urls=['one'])
if __name__=='__main__':unittest.main()
