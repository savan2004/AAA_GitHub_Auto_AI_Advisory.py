"""Pure policy only. No network, webhook, billing or deployment mutations."""
from decimal import Decimal
from dataclasses import dataclass

@dataclass(frozen=True)
class Decision:
    target: str
    reason: str

def decide(active: str, used: Decimal | None, allowance: Decimal | None,
           credit_fresh: bool, railway_failed: bool, render_ready: bool,
           reset_verified: bool, railway_ready: bool) -> Decision:
    if active not in ("railway", "render", "none"):
        raise ValueError("invalid active host")
    valid = (credit_fresh and used is not None and allowance is not None
             and used.is_finite() and allowance.is_finite()
             and used >= 0 and allowance > 0)
    if active == "render":
        if valid and reset_verified and railway_ready and not railway_failed and used < allowance * Decimal("0.8"):
            return Decision("railway", "verified_reset")
        return Decision("render", "retain_backup")
    if railway_failed or (valid and used >= allowance * Decimal("0.8")):
        return Decision("render" if render_ready else "none", "outage_or_credit_threshold")
    if not valid:
        return Decision("none", "credit_unknown")
    return Decision("railway" if railway_ready else "none", "primary")
