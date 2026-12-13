"""Offline test suite: policy engine, audit chain, approval flow.

Network is replaced by FakeStellar, so these run anywhere:
    python -m unittest discover -s tests -v
"""

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from orbitguard.agent import AgentWallet
from orbitguard.audit import AuditLog
from orbitguard.policy import Decision, Policy, evaluate, parse_amount

VENDOR = "G" + "A" * 55
STRANGER = "G" + "B" * 55


class FakeStellar:
    """Records payments instead of submitting them."""

    def __init__(self):
        self.sent = []

    def send_payment(self, destination, amount, memo=""):
        self.sent.append((destination, amount))
        return f"faketx{len(self.sent):04d}"


def make_wallet(tmp, policy=None):
    fake = FakeStellar()
    wallet = AgentWallet(Path(tmp), wallet=fake)
    wallet.initialize(
        policy
        or Policy(
            per_tx_cap=Decimal("25"),
            daily_cap=Decimal("40"),
            approval_threshold=Decimal("10"),
            max_payments_per_day=3,
            allowlist=[VENDOR],
        )
    )
    return wallet, fake


class TestParseAmount(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_amount("0.0000001"), Decimal("0.0000001"))
        self.assertEqual(parse_amount("25"), Decimal("25"))

    def test_rejects_junk(self):
        for bad in ["abc", "", "0", "-5", "0.00000001"]:
            with self.assertRaises(ValueError, msg=bad):
                parse_amount(bad)


class TestPolicy(unittest.TestCase):
    def setUp(self):
        self.policy = Policy(
            per_tx_cap=Decimal("25"),
            daily_cap=Decimal("40"),
            approval_threshold=Decimal("10"),
            max_payments_per_day=3,
            allowlist=[VENDOR],
        )

    def verdict(self, dest, amount, spent="0", count=0):
        return evaluate(
            self.policy, dest, Decimal(amount), Decimal(spent), count
        )

    def test_small_allowlisted_payment_allowed(self):
        self.assertEqual(self.verdict(VENDOR, "5").decision, Decision.ALLOW)

    def test_stranger_denied_even_for_tiny_amount(self):
        v = self.verdict(STRANGER, "0.01")
        self.assertEqual((v.decision, v.reason), (Decision.DENY, "destination_not_allowlisted"))

    def test_per_tx_cap_is_hard_deny_not_approval(self):
        v = self.verdict(VENDOR, "26")
        self.assertEqual((v.decision, v.reason), (Decision.DENY, "exceeds_per_tx_cap"))

    def test_daily_cap_counts_prior_spend(self):
        v = self.verdict(VENDOR, "5", spent="36")
        self.assertEqual((v.decision, v.reason), (Decision.DENY, "exceeds_daily_cap"))

    def test_daily_count_cap(self):
        v = self.verdict(VENDOR, "1", count=3)
        self.assertEqual(v.reason, "exceeds_daily_payment_count")

    def test_large_but_legal_needs_human(self):
        v = self.verdict(VENDOR, "15")
        self.assertEqual(
            (v.decision, v.reason),
            (Decision.REQUIRE_APPROVAL, "above_approval_threshold"),
        )

    def test_empty_allowlist_allows_anyone(self):
        policy = Policy(allowlist=[])
        v = evaluate(policy, STRANGER, Decimal("1"), Decimal("0"), 0)
        self.assertEqual(v.decision, Decision.ALLOW)


class TestAuditLog(unittest.TestCase):
    def test_chain_verifies_and_detects_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = AuditLog(Path(tmp) / "audit.jsonl")
            log.append("payment_executed", amount="5", destination=VENDOR)
            log.append("payment_executed", amount="7", destination=VENDOR)
            ok, _ = log.verify()
            self.assertTrue(ok)
            spent, count = log.spent_last_24h()
            self.assertEqual((spent, count), (Decimal("12"), 2))

            # Tamper: rewrite history to hide the second payment's size.
            lines = (Path(tmp) / "audit.jsonl").read_text().splitlines()
            entry = json.loads(lines[1])
            entry["details"]["amount"] = "0.01"
            lines[1] = json.dumps(entry, sort_keys=True)
            (Path(tmp) / "audit.jsonl").write_text("\n".join(lines) + "\n")
            ok, message = log.verify()
            self.assertFalse(ok)
            self.assertIn("tampered", message)


class TestAgentWalletFlow(unittest.TestCase):
    def test_allow_deny_hold_approve_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            wallet, fake = make_wallet(tmp)

            r = wallet.request_payment(VENDOR, "5", reason="api credits")
            self.assertEqual(r.status, "executed")
            self.assertEqual(fake.sent, [(VENDOR, Decimal("5"))])

            r = wallet.request_payment(STRANGER, "5", reason="prompt injection?")
            self.assertEqual((r.status, r.reason), ("denied", "destination_not_allowlisted"))
            self.assertEqual(len(fake.sent), 1)  # nothing moved

            r = wallet.request_payment(VENDOR, "20", reason="monthly invoice")
            self.assertEqual(r.status, "pending_approval")
            self.assertEqual(len(fake.sent), 1)  # held, not sent

            r = wallet.approve(r.approval_id)
            self.assertEqual(r.status, "executed")
            self.assertEqual(fake.sent[-1], (VENDOR, Decimal("20")))

            # 5 + 20 = 25 spent of 40 daily cap; another 20 must now deny.
            r = wallet.request_payment(VENDOR, "20", reason="again")
            self.assertEqual((r.status, r.reason), ("denied", "exceeds_daily_cap"))

            ok, _ = wallet.audit.verify()
            self.assertTrue(ok)

    def test_approval_rechecks_policy_at_execution_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            wallet, fake = make_wallet(tmp)
            held = wallet.request_payment(VENDOR, "20", reason="invoice")
            # Meanwhile the agent spends 25 via approved small payments...
            wallet.request_payment(VENDOR, "10")
            wallet.request_payment(VENDOR, "10")
            wallet.request_payment(VENDOR, "5")
            # ...so approving the held 20 would break the 40 daily cap.
            r = wallet.approve(held.approval_id)
            self.assertEqual((r.status, r.reason), ("denied", "exceeds_daily_cap"))
            self.assertNotIn((VENDOR, Decimal("20")), fake.sent)

    def test_reject_and_unknown_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            wallet, _ = make_wallet(tmp)
            held = wallet.request_payment(VENDOR, "20")
            wallet.reject(held.approval_id)
            self.assertEqual(wallet.pending(), [])
            with self.assertRaises(KeyError):
                wallet.approve("does-not-exist")

    def test_secret_file_is_private_and_state_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            wallet, _ = make_wallet(tmp)
            mode = (Path(tmp) / "wallet.json").stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)
            # A fresh instance (new process) sees the same wallet + history.
            wallet.request_payment(VENDOR, "5")
            reopened = AgentWallet(Path(tmp), wallet=FakeStellar())
            self.assertEqual(reopened.public_key, wallet.public_key)
            spent, _ = reopened.audit.spent_last_24h()
            self.assertEqual(spent, Decimal("5"))


if __name__ == "__main__":
    unittest.main()
