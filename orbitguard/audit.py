"""Append-only, hash-chained audit log (JSON Lines).

Every payment request -- allowed, denied, held, approved, executed, failed --
is recorded. Each entry embeds the SHA-256 of the previous entry, so editing
or deleting history breaks the chain and is detectable with ``verify()``.
The log doubles as the source of truth for rolling-24h spending totals,
which means policy state survives restarts with no database.
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

GENESIS_HASH = "0" * 64


def _entry_hash(entry: dict) -> str:
    payload = {k: v for k, v in entry.items() if k != "hash"}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class AuditLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text().splitlines()
            if line.strip()
        ]

    def append(self, event: str, **details) -> dict:
        with self._lock:
            existing = self.entries()
            entry = {
                "seq": len(existing),
                "ts": datetime.now(timezone.utc).isoformat(),
                "event": event,
                "details": details,
                "prev_hash": existing[-1]["hash"] if existing else GENESIS_HASH,
            }
            entry["hash"] = _entry_hash(entry)
            with self.path.open("a") as fh:
                fh.write(json.dumps(entry, sort_keys=True) + "\n")
            return entry

    def verify(self) -> tuple[bool, str]:
        """Recompute the whole chain. Returns (ok, message)."""
        prev = GENESIS_HASH
        for i, entry in enumerate(self.entries()):
            if entry.get("seq") != i:
                return False, f"entry {i}: seq mismatch"
            if entry.get("prev_hash") != prev:
                return False, f"entry {i}: prev_hash mismatch (history edited?)"
            if entry.get("hash") != _entry_hash(entry):
                return False, f"entry {i}: hash mismatch (entry tampered)"
            prev = entry["hash"]
        return True, f"chain intact ({i + 1 if prev != GENESIS_HASH else 0} entries)"

    def spent_last_24h(self, now: datetime | None = None) -> tuple[Decimal, int]:
        """(total XLM executed, payment count) in the rolling last 24 hours."""
        now = now or datetime.now(timezone.utc)
        cutoff = now - timedelta(hours=24)
        total, count = Decimal("0"), 0
        for entry in self.entries():
            if entry["event"] != "payment_executed":
                continue
            if datetime.fromisoformat(entry["ts"]) >= cutoff:
                total += Decimal(entry["details"]["amount"])
                count += 1
        return total, count
