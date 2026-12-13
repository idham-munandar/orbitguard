# 🛰️ OrbitGuard — a payment guardrail for AI agents on Stellar

**AI agents are starting to spend money** — API credits, data feeds, compute,
invoices. Giving an agent a raw private key means one prompt injection, one
hallucinated address, or one runaway loop can drain the wallet. OrbitGuard is
the layer in between: **the agent asks, the policy decides, a human approves
the big stuff, and everything is written to a tamper-evident audit log.**

Built for **Stellar Hacks: Full Orbit** (Dec 2026). Testnet only — no real
funds, ever, in this prototype (the code refuses non-testnet Horizon URLs).

## How it works

```
AI agent ──request_payment(dest, amount, reason)──▶ OrbitGuard
                                                      │
                              ┌───────────────────────┼───────────────────────┐
                              ▼                       ▼                       ▼
                           DENY                 REQUIRE APPROVAL           ALLOW
                    (not allowlisted /        (legal but above the     (signed + submitted
                     over per-tx cap /         human threshold;         to Stellar testnet,
                     over daily cap /          held on disk until       tx hash returned)
                     too many today)           a human approves)
                              └───────────────────────┼───────────────────────┘
                                                      ▼
                                   hash-chained audit log (JSONL)
                                   every request, verdict & tx hash
```

Guardrails, all enforced before any signature is produced:

| Rule | Default | Behaviour |
|---|---|---|
| Destination allowlist | — | When set, non-allowlisted addresses are hard-denied, any amount. An empty allowlist allows any destination (caps still apply) — set one for production use |
| Per-transaction cap | 25 XLM | Hard deny — human approval cannot override |
| Rolling 24h cap | 40 XLM | Hard deny, computed from the audit log |
| Max payments / 24h | 20 | Hard deny (runaway-loop protection) |
| Human-approval threshold | 10 XLM | Legal but large → held for a human |

Two details that matter:

- **Approval re-checks policy at execution time.** A payment held for hours
  may no longer fit the daily cap; approving it then denies instead of paying.
- **The audit log is hash-chained** (each entry embeds the SHA-256 of the
  previous one) and doubles as the source of truth for 24h spend totals, so
  policy state survives restarts with no database. `audit --verify` detects
  any edited or deleted history.

## Quick start

Requires Python 3.10+. One dependency: `stellar-sdk`.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Full end-to-end scenario against Stellar testnet (real txs, fake money):
python demo.py
```

The demo creates a vendor + agent account, funds both via friendbot, then
walks through: small payment executes → stranger denied → over-cap denied →
large payment held → human approves → executes → daily cap denies the next
one → every tx hash verified back through Horizon. It writes
`evidence/testnet-run.json` (public keys + hashes only).

### Use it yourself

```bash
python -m orbitguard init --allow G...VENDOR... --per-tx-cap 25 --daily-cap 40 --approval-threshold 10
python -m orbitguard fund                      # friendbot, 10,000 test XLM
python -m orbitguard balance
python -m orbitguard pay G...VENDOR... 5 --reason "API credits"
python -m orbitguard pay G...VENDOR... 20 --reason "monthly invoice"   # held
python -m orbitguard pending
python -m orbitguard approve <approval_id>
python -m orbitguard audit --verify
python -m orbitguard dashboard                 # http://127.0.0.1:8765
```

The dashboard is the human's control room: live balance, policy, pending
approvals with approve/reject buttons, and the audit log with explorer links.

### Use it from agent code

```python
from orbitguard import AgentWallet

wallet = AgentWallet("state")
result = wallet.request_payment(vendor_address, "5", reason="API credits")
# result.status: "executed" | "denied" | "pending_approval"
# result.tx_hash set when executed; result.reason is machine-readable
```

## Tests

14 offline tests (policy engine, audit-chain tamper detection, approval
re-check, persistence, secret-file permissions) — no network needed:

```bash
python -m unittest discover -s tests -v
```

## On-chain evidence

Testnet accounts and transactions from the development run are recorded in
[`evidence/testnet-run.json`](evidence/testnet-run.json) and verifiable on
**Note:** the committed evidence file is currently partial — it records the
friendbot account creations; the guarded-payment transactions are added when
`python demo.py` completes a full run (it regenerates the file).
[stellar.expert (testnet)](https://stellar.expert/explorer/testnet) or via
Horizon (`https://horizon-testnet.stellar.org/transactions/<hash>`).
Re-running `python demo.py` regenerates the evidence with fresh accounts.

## Project layout

```
orbitguard/
  policy.py     pure decision engine (allow / deny / require approval)
  audit.py      hash-chained append-only log + 24h spend totals
  wallet.py     the only module touching keys/network (stellar-sdk + Horizon)
  agent.py      AgentWallet facade the AI agent talks to
  cli.py        command-line interface
  dashboard.py  local web control room (stdlib http.server)
demo.py         scripted end-to-end testnet scenario
tests/          offline unittest suite
evidence/       verifiable testnet run record
```

## Security notes & honest limitations

- **Testnet only.** `StellarWallet` raises on any non-testnet Horizon URL.
  Mainnet support would need a proper key-management story (hardware signer /
  multisig with the human as co-signer — Stellar supports this natively and
  it's the obvious next step), which is out of scope for a hackathon prototype.
- The secret key lives in `state/wallet.json` (mode `0600`, gitignored).
  Keys are generated at runtime; none are committed. The threat model is
  "agent misbehaves / is manipulated", not "host is compromised" — if an
  attacker reads the state directory, the guardrails are moot.
- Native XLM payments only (no issued assets / Soroban contracts yet).
  Policy is per-wallet, single-process; the audit log assumes one writer.
- Amounts are `Decimal` end-to-end; sub-stroop amounts are rejected.

## Roadmap

1. **Soroban policy contract** — move caps/allowlist on-chain so guardrails
   hold even if the agent host is compromised; human co-signature via
   Stellar multisig thresholds.
2. Issued-asset support (USDC) + path payments.
3. MCP server wrapper so any LLM agent can call `request_payment` as a tool.
4. Per-vendor sub-budgets and scheduled/recurring payment approvals.

## License

MIT — see [LICENSE](LICENSE).
