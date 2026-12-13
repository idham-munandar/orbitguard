"""Local web dashboard (stdlib only, binds to 127.0.0.1).

Shows the agent's balance, policy, pending human approvals (with
approve/reject buttons), and the hash-chained audit log. This is the
human's control room: the agent asks, the human disposes.
"""

from __future__ import annotations

import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from .agent import AgentWallet

EXPLORER = "https://stellar.expert/explorer/testnet/tx/{}"

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>OrbitGuard — agent wallet control room</title>
<style>
 body{{font-family:system-ui,sans-serif;max-width:880px;margin:2rem auto;padding:0 1rem;background:#0b1020;color:#e8ecf8}}
 h1{{font-size:1.4rem}} h2{{font-size:1.05rem;margin-top:2rem;color:#9fd8ff}}
 .card{{background:#151c33;border:1px solid #26325c;border-radius:10px;padding:1rem 1.2rem}}
 code{{color:#ffd479;word-break:break-all}} table{{width:100%;border-collapse:collapse;font-size:.85rem}}
 td,th{{padding:.35rem .5rem;border-bottom:1px solid #26325c;text-align:left;vertical-align:top}}
 button{{background:#2b6cb0;color:#fff;border:0;border-radius:6px;padding:.35rem .8rem;cursor:pointer}}
 button.reject{{background:#9b2c2c}} .muted{{color:#93a0c4}} a{{color:#9fd8ff}}
</style></head><body>
<h1>🛰️ OrbitGuard — agent wallet control room <span class="muted">(Stellar testnet)</span></h1>
<div class="card">
 <p>Agent address<br><code>{address}</code></p>
 <p>Balance: <strong>{balance} XLM</strong> &nbsp;·&nbsp; Spent last 24h:
    <strong>{spent} XLM</strong> ({count} payments) &nbsp;·&nbsp; Audit chain: <strong>{chain}</strong></p>
 <p class="muted">Policy: per-tx cap {per_tx} XLM · daily cap {daily} XLM ·
    human approval above {threshold} XLM · max {max_count} payments/day<br>
    Allowlist: {allowlist}</p>
</div>
<h2>Pending human approvals ({pending_count})</h2>
{pending}
<h2>Audit log (hash-chained, newest first)</h2>
<div class="card"><table><tr><th>#</th><th>Time (UTC)</th><th>Event</th><th>Details</th></tr>
{audit_rows}</table></div>
</body></html>"""


def _render(wallet: AgentWallet) -> str:
    policy = wallet.policy
    spent, count = wallet.audit.spent_last_24h()
    ok, chain_msg = wallet.audit.verify()
    try:
        balance = str(wallet.stellar.balance())
    except Exception:
        balance = "(unavailable — account not funded yet?)"

    pending = wallet.pending()
    if pending:
        rows = "".join(
            "<tr><td><code>{id}</code></td><td>{amount} XLM → <code>{dest}</code>"
            "<br><span class='muted'>{reason}</span></td>"
            "<td><form method='post' action='/approve'>"
            "<input type='hidden' name='approval_id' value='{id}'>"
            "<button>Approve &amp; pay</button></form></td>"
            "<td><form method='post' action='/reject'>"
            "<input type='hidden' name='approval_id' value='{id}'>"
            "<button class='reject'>Reject</button></form></td></tr>".format(
                id=html.escape(item["approval_id"]),
                amount=html.escape(item["amount"]),
                dest=html.escape(item["destination"]),
                reason=html.escape(item.get("reason", "")),
            )
            for item in pending
        )
        pending_html = f"<div class='card'><table>{rows}</table></div>"
    else:
        pending_html = "<p class='muted'>Nothing waiting. The agent is behaving.</p>"

    audit_rows = ""
    for entry in reversed(wallet.audit.entries()[-50:]):
        details = html.escape(json.dumps(entry["details"]))
        tx = entry["details"].get("tx_hash")
        if tx:
            details += f'<br><a href="{EXPLORER.format(tx)}" target="_blank">verify on stellar.expert ↗</a>'
        audit_rows += (
            f"<tr><td>{entry['seq']}</td><td>{html.escape(entry['ts'][:19])}</td>"
            f"<td>{html.escape(entry['event'])}</td><td><code>{details}</code></td></tr>"
        )

    return PAGE.format(
        address=html.escape(wallet.public_key),
        balance=html.escape(balance),
        spent=spent,
        count=count,
        chain=("✅ " if ok else "❌ ") + html.escape(chain_msg),
        per_tx=policy.per_tx_cap,
        daily=policy.daily_cap,
        threshold=policy.approval_threshold,
        max_count=policy.max_payments_per_day,
        allowlist=html.escape(", ".join(policy.allowlist) or "(any destination)"),
        pending_count=len(pending),
        pending=pending_html,
        audit_rows=audit_rows or "<tr><td colspan='4'>No entries yet.</td></tr>",
    )


def serve(wallet: AgentWallet, port: int = 8765) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = _render(wallet).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            form = parse_qs(self.rfile.read(length).decode())
            approval_id = form.get("approval_id", [""])[0]
            try:
                if self.path == "/approve":
                    wallet.approve(approval_id)
                elif self.path == "/reject":
                    wallet.reject(approval_id)
            except Exception as exc:  # surface, don't crash the dashboard
                wallet.audit.append("dashboard_error", error=str(exc)[:300])
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()

        def log_message(self, *args):  # keep console quiet
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"OrbitGuard dashboard: http://127.0.0.1:{port}  (Ctrl-C to stop)")
    server.serve_forever()
