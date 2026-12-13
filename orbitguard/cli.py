"""Command-line interface.

    python -m orbitguard init --allow G... --allow G...
    python -m orbitguard fund
    python -m orbitguard balance
    python -m orbitguard pay <destination> <amount> --reason "..."
    python -m orbitguard pending
    python -m orbitguard approve <approval_id>
    python -m orbitguard reject <approval_id>
    python -m orbitguard audit [--verify]
    python -m orbitguard dashboard [--port 8765]
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

from .agent import AgentWallet
from .policy import Policy

EXPLORER = "https://stellar.expert/explorer/testnet/tx/{}"


def _wallet(args) -> AgentWallet:
    return AgentWallet(Path(args.state))


def cmd_init(args) -> int:
    policy = Policy(
        per_tx_cap=Decimal(args.per_tx_cap),
        daily_cap=Decimal(args.daily_cap),
        approval_threshold=Decimal(args.approval_threshold),
        max_payments_per_day=args.max_payments_per_day,
        allowlist=args.allow or [],
    )
    wallet = _wallet(args)
    public_key = wallet.initialize(policy)
    print(f"Agent wallet created (testnet): {public_key}")
    print(f"Policy: {json.dumps(policy.to_dict(), indent=2)}")
    print("Next: python -m orbitguard fund")
    return 0


def cmd_fund(args) -> int:
    wallet = _wallet(args)
    result = wallet.stellar.fund_with_friendbot()
    wallet.audit.append("wallet_funded", tx_hash=result.get("hash", ""))
    print(f"Funded via friendbot. Balance: {wallet.stellar.balance()} XLM (testnet)")
    return 0


def cmd_balance(args) -> int:
    wallet = _wallet(args)
    spent, count = wallet.audit.spent_last_24h()
    print(f"Address : {wallet.public_key}")
    print(f"Balance : {wallet.stellar.balance()} XLM (testnet)")
    print(f"Spent 24h: {spent} XLM across {count} payment(s)")
    print(f"Policy  : {json.dumps(wallet.policy.to_dict())}")
    return 0


def cmd_pay(args) -> int:
    wallet = _wallet(args)
    result = wallet.request_payment(args.destination, args.amount, reason=args.reason)
    print(json.dumps(result.to_dict(), indent=2))
    if result.tx_hash:
        print(f"Verify: {EXPLORER.format(result.tx_hash)}")
    return 0 if result.status != "denied" else 2


def cmd_pending(args) -> int:
    items = _wallet(args).pending()
    print(json.dumps(items, indent=2) if items else "No pending approvals.")
    return 0


def cmd_approve(args) -> int:
    result = _wallet(args).approve(args.approval_id)
    print(json.dumps(result.to_dict(), indent=2))
    if result.tx_hash:
        print(f"Verify: {EXPLORER.format(result.tx_hash)}")
    return 0 if result.status == "executed" else 2


def cmd_reject(args) -> int:
    _wallet(args).reject(args.approval_id)
    print(f"Rejected {args.approval_id}")
    return 0


def cmd_audit(args) -> int:
    wallet = _wallet(args)
    if args.verify:
        ok, message = wallet.audit.verify()
        print(("OK: " if ok else "BROKEN: ") + message)
        return 0 if ok else 1
    for entry in wallet.audit.entries():
        print(
            f"#{entry['seq']:<3} {entry['ts']}  {entry['event']:<20} "
            f"{json.dumps(entry['details'])}"
        )
    return 0


def cmd_dashboard(args) -> int:
    from .dashboard import serve

    serve(_wallet(args), port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orbitguard", description=__doc__)
    parser.add_argument(
        "--state",
        default="state",
        help="state directory (default: ./state, gitignored)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create agent wallet + policy")
    p.add_argument("--per-tx-cap", default="25")
    p.add_argument("--daily-cap", default="100")
    p.add_argument("--approval-threshold", default="10")
    p.add_argument("--max-payments-per-day", type=int, default=20)
    p.add_argument("--allow", action="append", help="allowlisted destination (repeatable)")
    p.set_defaults(func=cmd_init)

    sub.add_parser("fund", help="fund via testnet friendbot").set_defaults(func=cmd_fund)
    sub.add_parser("balance", help="balance + policy + 24h spend").set_defaults(func=cmd_balance)

    p = sub.add_parser("pay", help="agent requests a payment (policy decides)")
    p.add_argument("destination")
    p.add_argument("amount", help="amount in XLM, e.g. 5 or 0.25")
    p.add_argument("--reason", default="")
    p.set_defaults(func=cmd_pay)

    sub.add_parser("pending", help="list held approvals").set_defaults(func=cmd_pending)

    p = sub.add_parser("approve", help="human approves a held payment")
    p.add_argument("approval_id")
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("reject", help="human rejects a held payment")
    p.add_argument("approval_id")
    p.set_defaults(func=cmd_reject)

    p = sub.add_parser("audit", help="show audit log")
    p.add_argument("--verify", action="store_true", help="verify hash chain only")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("dashboard", help="serve local web dashboard")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=cmd_dashboard)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (RuntimeError, KeyError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
