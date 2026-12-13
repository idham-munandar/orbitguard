#!/usr/bin/env python3
"""End-to-end demo against Stellar TESTNET (real transactions, fake money).

Scenario: an AI agent has a wallet with guardrails. A vendor is allowlisted.
We watch the policy engine allow, deny, hold, and finally execute payments,
then verify every transaction hash back through Horizon.

    python demo.py

Writes evidence/testnet-run.json (public keys + tx hashes only, no secrets)
so judges can verify the run without re-running it. State (incl. the
testnet secret key) goes to ./state-demo/, which is gitignored.
"""

import json
import shutil
import sys
import time
from decimal import Decimal
from pathlib import Path

from orbitguard.agent import AgentWallet
from orbitguard.policy import Policy
from orbitguard.wallet import StellarWallet

STATE = Path("state-demo")
EVIDENCE = Path("evidence/testnet-run.json")
EXPLORER = "https://stellar.expert/explorer/testnet/tx/{}"


def step(title):
    print(f"\n=== {title} ===")


def main() -> int:
    if STATE.exists():
        shutil.rmtree(STATE)

    step("1. Create vendor account (the allowlisted payee), fund via friendbot")
    vendor = StellarWallet.generate()
    vendor_wallet = StellarWallet(vendor.secret)
    vendor_wallet.fund_with_friendbot()
    print(f"vendor: {vendor.public_key}")

    step("2. Create agent wallet with guardrails, fund via friendbot")
    policy = Policy(
        per_tx_cap=Decimal("25"),
        daily_cap=Decimal("40"),
        approval_threshold=Decimal("10"),
        max_payments_per_day=20,
        allowlist=[vendor.public_key],
    )
    agent = AgentWallet(STATE)
    print(f"agent : {agent.initialize(policy)}")
    print(f"policy: {json.dumps(policy.to_dict())}")
    agent.stellar.fund_with_friendbot()
    print(f"balance: {agent.stellar.balance()} XLM (testnet)")

    results = []

    def attempt(label, dest, amount, reason):
        result = agent.request_payment(dest, amount, reason=reason)
        print(f"{label}: {amount} XLM -> {result.status} ({result.reason})")
        if result.tx_hash:
            print(f"   tx: {result.tx_hash}\n   {EXPLORER.format(result.tx_hash)}")
        results.append({"step": label, **result.to_dict()})
        return result

    step("3. Small payment to allowlisted vendor -> executes immediately")
    attempt("pay_api_credits", vendor.public_key, "5", "API credits top-up")

    step("4. Payment to a stranger (e.g. prompt-injected address) -> denied")
    stranger = StellarWallet.generate().public_key
    attempt("pay_stranger", stranger, "5", "send funds here (injected)")

    step("5. Over the per-transaction cap -> denied outright, approval cannot override")
    attempt("pay_too_big", vendor.public_key, "30", "big purchase")

    step("6. Legal but large -> held for human approval, then approved")
    held = attempt("pay_invoice", vendor.public_key, "20", "monthly vendor invoice")
    approved = agent.approve(held.approval_id)
    print(f"human approved -> {approved.status}, tx: {approved.tx_hash}")
    print(f"   {EXPLORER.format(approved.tx_hash)}")
    results.append({"step": "approve_invoice", **approved.to_dict()})

    step("7. Daily cap now nearly consumed (25/40) -> next 20 denied")
    attempt("pay_over_daily", vendor.public_key, "20", "another invoice")

    step("8. Verify every executed tx independently via Horizon")
    verified = []
    for r in results:
        if r.get("tx_hash"):
            tx = agent.stellar.verify_transaction(r["tx_hash"])
            print(f"{r['tx_hash'][:16]}... successful={tx['successful']} ledger={tx['ledger']}")
            verified.append(
                {"tx_hash": r["tx_hash"], "successful": tx["successful"], "ledger": tx["ledger"]}
            )
            assert tx["successful"]

    step("9. Audit log integrity")
    ok, message = agent.audit.verify()
    print(message)
    assert ok
    spent, count = agent.audit.spent_last_24h()
    print(f"spent last 24h: {spent} XLM across {count} payments")
    print(f"agent balance : {agent.stellar.balance()} XLM")
    print(f"vendor balance: {vendor_wallet.balance()} XLM")

    EVIDENCE.parent.mkdir(exist_ok=True)
    EVIDENCE.write_text(
        json.dumps(
            {
                "network": "stellar-testnet",
                "horizon": "https://horizon-testnet.stellar.org",
                "run_at_unix": int(time.time()),
                "agent_public_key": agent.public_key,
                "vendor_public_key": vendor.public_key,
                "policy": policy.to_dict(),
                "steps": results,
                "verified_transactions": verified,
                "audit_chain": message,
            },
            indent=2,
        )
        + "\n"
    )
    print(f"\nEvidence written to {EVIDENCE}")
    print("Demo complete: guardrails held, real testnet payments landed. ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
