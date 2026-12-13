"""AgentWallet: the facade an AI agent talks to.

    wallet = AgentWallet(state_dir)
    result = wallet.request_payment(dest, "5", reason="pay for API credits")
    # result.status: "executed" | "denied" | "pending_approval"

The agent can *ask*. Only the policy engine (and, above the threshold, a
human) can say yes. Pending approvals persist on disk so a human can review
them later from the CLI or dashboard, even after the agent process exits.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .audit import AuditLog
from .policy import Decision, Policy, evaluate, parse_amount
from .wallet import StellarWallet


@dataclass
class PaymentResult:
    status: str  # executed | denied | pending_approval
    reason: str
    amount: str
    destination: str
    tx_hash: str | None = None
    approval_id: str | None = None

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


class AgentWallet:
    """State lives in ``state_dir``: wallet.json (secret+policy, gitignored),
    audit.jsonl (hash-chained log), pending.json (held approvals)."""

    def __init__(self, state_dir: str | Path, wallet: StellarWallet | None = None):
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.audit = AuditLog(self.state_dir / "audit.jsonl")
        self._wallet_override = wallet  # injectable for tests

    # -- setup -------------------------------------------------------------
    @property
    def _config_path(self) -> Path:
        return self.state_dir / "wallet.json"

    @property
    def _pending_path(self) -> Path:
        return self.state_dir / "pending.json"

    def is_initialized(self) -> bool:
        return self._config_path.exists()

    def initialize(self, policy: Policy) -> str:
        """Generate a fresh testnet keypair and store it (mode 0600)."""
        if self.is_initialized():
            raise RuntimeError(f"already initialized in {self.state_dir}")
        keypair = StellarWallet.generate()
        config = {
            "secret": keypair.secret,
            "public_key": keypair.public_key,
            "policy": policy.to_dict(),
        }
        self._config_path.write_text(json.dumps(config, indent=2))
        self._config_path.chmod(0o600)
        self.audit.append(
            "wallet_initialized",
            public_key=keypair.public_key,
            policy=policy.to_dict(),
        )
        return keypair.public_key

    def _config(self) -> dict:
        if not self.is_initialized():
            raise RuntimeError("wallet not initialized; run `orbitguard init` first")
        return json.loads(self._config_path.read_text())

    @property
    def public_key(self) -> str:
        return self._config()["public_key"]

    @property
    def policy(self) -> Policy:
        return Policy.from_dict(self._config()["policy"])

    @property
    def stellar(self) -> StellarWallet:
        if self._wallet_override is not None:
            return self._wallet_override
        return StellarWallet(self._config()["secret"])

    # -- pending approvals ---------------------------------------------------
    def pending(self) -> list[dict]:
        if not self._pending_path.exists():
            return []
        return json.loads(self._pending_path.read_text())

    def _save_pending(self, items: list[dict]) -> None:
        self._pending_path.write_text(json.dumps(items, indent=2))

    # -- the core API --------------------------------------------------------
    def request_payment(
        self, destination: str, amount_raw: str | Decimal, reason: str = ""
    ) -> PaymentResult:
        amount = parse_amount(amount_raw)
        spent, count = self.audit.spent_last_24h()
        verdict = evaluate(self.policy, destination, amount, spent, count)
        self.audit.append(
            "payment_requested",
            destination=destination,
            amount=str(amount),
            reason=reason,
            verdict=verdict.decision.value,
            verdict_reason=verdict.reason,
        )
        if verdict.decision is Decision.DENY:
            return PaymentResult("denied", verdict.reason, str(amount), destination)
        if verdict.decision is Decision.REQUIRE_APPROVAL:
            approval_id = uuid.uuid4().hex[:12]
            items = self.pending()
            items.append(
                {
                    "approval_id": approval_id,
                    "destination": destination,
                    "amount": str(amount),
                    "reason": reason,
                }
            )
            self._save_pending(items)
            self.audit.append(
                "approval_requested",
                approval_id=approval_id,
                destination=destination,
                amount=str(amount),
            )
            return PaymentResult(
                "pending_approval",
                verdict.reason,
                str(amount),
                destination,
                approval_id=approval_id,
            )
        return self._execute(destination, amount, reason)

    def approve(self, approval_id: str) -> PaymentResult:
        """Human approval. Policy is re-checked at execution time -- a payment
        that was legal when requested may no longer be (e.g. daily cap since
        consumed by other payments)."""
        items = self.pending()
        match = [i for i in items if i["approval_id"] == approval_id]
        if not match:
            raise KeyError(f"no pending approval {approval_id!r}")
        item = match[0]
        self._save_pending([i for i in items if i["approval_id"] != approval_id])
        amount = Decimal(item["amount"])
        spent, count = self.audit.spent_last_24h()
        # Re-check hard limits only; the approval threshold is what the
        # human just satisfied, so evaluate against a raised threshold.
        policy = self.policy
        policy.approval_threshold = amount
        verdict = evaluate(policy, item["destination"], amount, spent, count)
        self.audit.append(
            "approval_granted",
            approval_id=approval_id,
            recheck=verdict.decision.value,
            recheck_reason=verdict.reason,
        )
        if verdict.decision is Decision.DENY:
            return PaymentResult(
                "denied", verdict.reason, item["amount"], item["destination"]
            )
        return self._execute(item["destination"], amount, item.get("reason", ""))

    def reject(self, approval_id: str) -> None:
        items = self.pending()
        if not any(i["approval_id"] == approval_id for i in items):
            raise KeyError(f"no pending approval {approval_id!r}")
        self._save_pending([i for i in items if i["approval_id"] != approval_id])
        self.audit.append("approval_rejected", approval_id=approval_id)

    def _execute(self, destination: str, amount: Decimal, reason: str) -> PaymentResult:
        try:
            tx_hash = self.stellar.send_payment(destination, amount, memo="orbitguard")
        except Exception as exc:  # network/Horizon errors must not vanish
            self.audit.append(
                "payment_failed",
                destination=destination,
                amount=str(amount),
                error=str(exc)[:300],
            )
            raise
        self.audit.append(
            "payment_executed",
            destination=destination,
            amount=str(amount),
            reason=reason,
            tx_hash=tx_hash,
        )
        return PaymentResult(
            "executed", "within_policy", str(amount), destination, tx_hash=tx_hash
        )
