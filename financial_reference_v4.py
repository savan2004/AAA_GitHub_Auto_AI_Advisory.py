"""Shadow financial reference; explicit FY definitions, no data fetching or recommendations."""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext
import re

FIELDS = frozenset(('revenue', 'parent_profit', 'ebit', 'parent_equity',
                    'total_equity', 'debt', 'assets', 'current_liabilities', 'weighted_shares'))

@dataclass(frozen=True)
class Fiscal:
    isin: str
    start: date
    end: date
    published: date
    scope: str
    basis: str
    # All monetary amounts in INR; weighted shares in individual shares.
    values: dict


def _validated(f, as_of, verify):
    if (not isinstance(f, Fiscal) or not isinstance(f.isin, str)
            or not re.fullmatch(r'IN[A-Z0-9]{9}[0-9]', f.isin)
            or any(type(d) is not date for d in (f.start, f.end, f.published))
            or not 350 <= (f.end-f.start).days+1 <= 380
            or not f.end <= f.published <= as_of
            or f.scope not in ('standalone', 'consolidated')
            or not isinstance(f.basis, str) or not re.fullmatch(r'[0-9a-f]{64}', f.basis)
            or not isinstance(f.values, dict) or not set(f.values) <= FIELDS):
        raise ValueError('invalid annual statement')
    for value in f.values.values():
        if (not isinstance(value, Decimal) or not value.is_finite()
                or abs(value) > Decimal('1e20') or value.as_tuple().exponent < -12):
            raise ValueError('invalid normalized amount')
    if verify(f) is not True:
        raise ValueError('independent evidence required')


def calculate(current, previous, *, as_of, verify, lender=False):
    """Annual ratios only. Caller verifies units, field meanings, publication and basis.

    Parent profit means profit attributable to ordinary owners after preferred
    dividends; weighted shares and both periods use a consistent restated basis.
    ROCE = EBIT / average (assets minus current liabilities). Debt is gross
    interest-bearing debt. Nonpositive denominators return None; no fallback.
    """
    if type(as_of) is not date or type(lender) is not bool or not callable(verify):
        raise ValueError('invalid evidence policy')
    for f in (current, previous):
        _validated(f, as_of, verify)
    if (current.isin != previous.isin or current.scope != previous.scope
            or current.basis != previous.basis or current.start-previous.end != timedelta(days=1)):
        raise ValueError('incomparable annual periods')
    a, b = current.values, previous.values
    def ratio(num, den, scale=1):
        return None if num is None or den is None or den <= 0 else num/den*scale
    def avg(field):
        x, y = a.get(field), b.get(field)
        return (x+y)/2 if x is not None and y is not None and x>0 and y>0 else None
    def capital(v):
        x, y = v.get('assets'), v.get('current_liabilities')
        return x-y if x is not None and y is not None and y>=0 and x>y else None
    def growth(field):
        x, y = a.get(field), b.get(field)
        return ratio(x-y,y,100) if x is not None and y is not None else None
    with localcontext() as ctx:
        ctx.prec = 34
        ca, cb = capital(a), capital(b)
        ce = (ca+cb)/2 if ca is not None and cb is not None else None
        debt = a.get('debt')
        return {'eps_fy_inr': ratio(a.get('parent_profit'),a.get('weighted_shares')),
                'roe_fy_pct': ratio(a.get('parent_profit'),avg('parent_equity'),100),
                'roce_fy_pct': None if lender else ratio(a.get('ebit'),ce,100),
                'debt_equity_fy_x': None if lender or debt is None or debt<0 else ratio(debt,a.get('total_equity')),
                'revenue_growth_yoy_pct': growth('revenue'),
                'profit_growth_yoy_pct': growth('parent_profit')}


def pe_fy(price, eps, *, price_verified=False, same_share_basis=False):
    """Explicit FY P/E, not trailing-twelve-month P/E."""
    if price_verified is not True or same_share_basis is not True:
        return None
    if not all(isinstance(v, Decimal) and v.is_finite() and v>0 for v in (price,eps)):
        return None
    with localcontext() as ctx:
        ctx.prec=34
        return price/eps
