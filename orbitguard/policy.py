"""Spending-policy engine for an AI agent's Stellar wallet.

The agent never touches keys directly. It *requests* a payment; this engine
decides one of three outcomes:

- ``ALLOW``             -- execute immediately
- ``REQUIRE_APPROVAL``  -- hold for a human to approve
- ``DENY``              -- refuse, with a machine-readable reason

Hard limits (allowlist, per-transaction cap, rolling daily cap, daily count)
are checked first and cannot be overridden by approval. The approval
threshold is checked last: a payment that is legal but large still waits
for a human.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import Enum


class Decision(Enum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


@dataclass(frozen=True)
class Verdict:
    decision: Decision
    reason: str

    @property
    def allowed(self) -> bool:
        return self.decision is Decision.ALLOW


@dataclass
class Policy:
    """All amounts are in XLM. ``None`` disables a limit (not recommended)."""

    per_tx_cap: Decimal = Decimal("25")
    daily_cap: Decimal = Decimal("100")
    approval_threshold: Decimal = Decimal("10")
    max_payments_per_day: int = 20
    # Empty allowlist = allow any destination. Non-empty = only these.
    allowlist: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "per_tx_cap": str(self.per_tx_cap),
            "daily_cap": str(self.daily_cap),
            "approval_threshold": str(self.approval_threshold),
            "max_payments_per_day": self.max_payments_per_day,
            "allowlist": list(self.allowlist),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Policy":
        return cls(
            per_tx_cap=Decimal(data["per_tx_cap"]),
            daily_cap=Decimal(data["daily_cap"]),
            approval_threshold=Decimal(data["approval_threshold"]),
            max_payments_per_day=int(data["max_payments_per_day"]),
            allowlist=list(data.get("allowlist", [])),
        )


def parse_amount(raw: str | Decimal) -> Decimal:
    """Parse an XLM amount, rejecting junk, zero/negative, and >7 decimals
    (Stellar's smallest unit is 1 stroop = 0.0000001 XLM)."""
    try:
        amount = Decimal(str(raw))
    except InvalidOperation as exc:
        raise ValueError(f"invalid amount: {raw!r}") from exc
    if amount <= 0:
        raise ValueError("amount must be positive")
    if -amount.as_tuple().exponent > 7:
        raise ValueError("amount has more than 7 decimal places (below 1 stroop)")
    return amount


def evaluate(
    policy: Policy,
    destination: str,
    amount: Decimal,
    spent_last_24h: Decimal,
    payments_last_24h: int,
) -> Verdict:
    """Pure function: same inputs, same verdict. History comes from the
    audit log, so the policy engine itself holds no state."""
    if policy.allowlist and destination not in policy.allowlist:
        return Verdict(Decision.DENY, "destination_not_allowlisted")
    if amount > policy.per_tx_cap:
        return Verdict(Decision.DENY, "exceeds_per_tx_cap")
    if spent_last_24h + amount > policy.daily_cap:
        return Verdict(Decision.DENY, "exceeds_daily_cap")
    if payments_last_24h >= policy.max_payments_per_day:
        return Verdict(Decision.DENY, "exceeds_daily_payment_count")
    if amount > policy.approval_threshold:
        return Verdict(Decision.REQUIRE_APPROVAL, "above_approval_threshold")
    return Verdict(Decision.ALLOW, "within_policy")
