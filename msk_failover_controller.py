"""Failover decision sequencing, no provider calls or scheduled polling.

A provider request being accepted is not evidence of termination.
All evidence must come from the configured service identity and current cycle.
Do not replay an unresolved action automatically.
"""
from dataclasses import dataclass
from decimal import Decimal
from msk_failover_policy import decide
from msk_host_authority import HOSTS

@dataclass(frozen=True)
class Observation:
    active: str
    epoch: int
    backup: str
    used: Decimal | None
    allowance: Decimal | None
    credit_fresh: bool
    railway_failed: bool
    backup_ready: bool
    railway_ready: bool
    reset_verified: bool
    # Proof is independently verified by the provider adapter, not HTTP health.
    old_stopped: bool = False
    target_standby_ready: bool = False
    shared_state_verified: bool = False
    old_autorestart_disabled: bool = False
    unresolved_action: bool = False

@dataclass(frozen=True)
class Step:
    action: str
    target: str
    epoch: int
    reason: str

def next_step(o: Observation) -> Step:
    if o.active not in HOSTS or o.backup not in {"render_new", "render_old"}:
        raise ValueError("invalid configured host")
    if type(o.epoch) is not int or o.epoch < 0:
        raise ValueError("invalid epoch")
    if o.active != "railway" and o.active != o.backup:
        raise ValueError("active backup mismatch")
    def result(action, target, reason):
        return Step(action, target, o.epoch, reason)
    if o.unresolved_action:
        return result("RECONCILE", o.active, "unresolved previous operation")
    d = decide("railway" if o.active == "railway" else "render",
               o.used, o.allowance, o.credit_fresh, o.railway_failed,
               o.backup_ready, o.reset_verified, o.railway_ready)
    if d.target == "none":
        # An unknown credit feed cannot justify shutting down a working host.
        return result("HOLD", o.active, d.reason)
    target = o.backup if d.target == "render" else "railway"
    if target == o.active:
        return result("HOLD", target, d.reason)
    if not o.shared_state_verified:
        return result("HOLD", o.active, "shared durable state unverified")
    if not o.target_standby_ready:
        return result("PREPARE_STANDBY", target, d.reason)
    if not o.old_autorestart_disabled:
        return result("FENCE_OLD_HOST", o.active, d.reason)
    if not o.old_stopped:
        return result("STOP_OLD_HOST", o.active, d.reason)
    return result("TRANSFER_AUTHORITY", target, d.reason)
