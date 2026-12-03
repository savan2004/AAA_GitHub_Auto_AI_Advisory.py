import unittest
from indicator_reference_v4 import calculate


def rows(closes, spread=1):
    return [(c,c+spread,c-spread,c) for c in closes]


def run(closes, spread=1):
    return calculate(rows(closes, spread), completed_verified=True, basis_verified=True)


class ReferenceTests(unittest.TestCase):
    def test_flat(self):
        r=run([100]*200,0)
        for name in ('macd','macd_signal','macd_hist','atr14','adx14','plus_di14','minus_di14'):
            self.assertEqual(r[name],0)
        self.assertEqual(r['rsi14'],50)
        self.assertEqual(r['sma200'],100)
        self.assertEqual(r['bb_upper'],100)

    def test_linear_rise(self):
        r=run(list(range(100,300)))
        self.assertAlmostEqual(r['rsi14'],100)
        self.assertAlmostEqual(r['ema20'],289.5)
        self.assertAlmostEqual(r['sma50'],274.5)
        self.assertAlmostEqual(r['macd'],7)
        self.assertAlmostEqual(r['macd_signal'],7)
        self.assertAlmostEqual(r['atr14'],2)
        self.assertAlmostEqual(r['plus_di14'],50)
        self.assertAlmostEqual(r['adx14'],100)

    def test_linear_fall(self):
        r=run(list(range(300,100,-1)))
        self.assertAlmostEqual(r['rsi14'],0)
        self.assertAlmostEqual(r['macd'],-7)
        self.assertAlmostEqual(r['minus_di14'],50)
        self.assertAlmostEqual(r['adx14'],100)

    def test_exact_warmups(self):
        for field,n in [('rsi14',15),('atr14',15),('adx14',28),('ema20',20),('macd',26),('macd_signal',34),('sma50',50),('sma200',200),('prior_support20',21)]:
            self.assertIsNone(run([100]*(n-1))[field])
            self.assertIsNotNone(run([100]*n)[field])

    def test_gap_true_range(self):
        r=run([100]*14+[110])
        self.assertAlmostEqual(r['atr14'],(13*2+11)/14)
        self.assertEqual(r['rsi14'],100)

    def test_prior_levels_exclude_current_bar(self):
        r=run([100]*20+[150])
        self.assertEqual(r['prior_support20'],99)
        self.assertEqual(r['prior_resistance20'],101)

    def test_validation(self):
        for b in [(100,90,99,100),(100,101,99,float('nan')),(True,101,99,100),(100,101,0,100)]:
            with self.assertRaises(ValueError):
                calculate([b],completed_verified=True,basis_verified=True)
        with self.assertRaises(ValueError): calculate(rows([100]*30))
        with self.assertRaises(ValueError): calculate(rows([100]*30),completed_verified=True)
        with self.assertRaises(ValueError): run([100]*2001)

    def test_bollinger_population_stddev(self):
        r=run([99,101]*10)
        self.assertEqual((r['bb_mid'],r['bb_lower'],r['bb_upper']),(100,98,102))


if __name__ == '__main__': unittest.main()
