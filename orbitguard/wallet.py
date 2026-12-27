"""Stellar network operations (testnet by default).

Thin wrapper over stellar-sdk + Horizon REST. This is the only module that
touches secret keys or the network, which keeps the trust boundary small:
policy and audit code can be reviewed (and tested) without either.
"""

from __future__ import annotations

import json
import time
import urllib.request
from decimal import Decimal

from stellar_sdk import Asset, Keypair, Network, Server, TransactionBuilder
from stellar_sdk.client.requests_client import RequestsClient
from stellar_sdk.exceptions import NotFoundError

TESTNET_HORIZON = "https://horizon-testnet.stellar.org"
FRIENDBOT = "https://friendbot.stellar.org"


class StellarWallet:
    def __init__(self, secret: str, horizon_url: str = TESTNET_HORIZON):
        self.keypair = Keypair.from_secret(secret)
        # Generous POST timeout: Horizon can be slow to respond to a
        # submission even when the transaction lands fine. Retries are
        # handled explicitly in send_payment (same envelope = same hash,
        # so resubmission is idempotent), not blindly by the HTTP layer.
        client = RequestsClient(num_retries=0, request_timeout=30, post_timeout=90)
        self.server = Server(horizon_url, client=client)
        # OrbitGuard is testnet-only in this prototype. Refusing mainnet
        # here is deliberate: an agent wallet should never silently gain
        # the ability to move real funds.
        if "testnet" not in horizon_url:
            raise ValueError("OrbitGuard prototype is testnet-only")
        self.passphrase = Network.TESTNET_NETWORK_PASSPHRASE

    @property
    def public_key(self) -> str:
        return self.keypair.public_key

    @staticmethod
    def generate() -> Keypair:
        return Keypair.random()

    def fund_with_friendbot(self) -> dict:
        """Create + fund this account on testnet (10,000 test XLM)."""
        url = f"{FRIENDBOT}/?addr={self.public_key}"
        # Friendbot rejects the default Python-urllib user agent (403);
        # identify the client explicitly, as any well-behaved app should.
        request = urllib.request.Request(
            url, headers={"User-Agent": "orbitguard/0.1 (stellar-hacks prototype)"}
        )
        with urllib.request.urlopen(request, timeout=30) as resp:
            return json.loads(resp.read())

    def balance(self) -> Decimal:
        account = self.server.accounts().account_id(self.public_key).call()
        for bal in account["balances"]:
            if bal["asset_type"] == "native":
                return Decimal(bal["balance"])
        return Decimal("0")

    def send_payment(self, destination: str, amount: Decimal, memo: str = "") -> str:
        """Sign and submit a native XLM payment. Returns the tx hash."""
        source = self.server.load_account(self.public_key)
        builder = TransactionBuilder(
            source_account=source,
            network_passphrase=self.passphrase,
            # Max fee per operation (stroops), not the fee necessarily
            # charged. Testnet is surge-priced by bot traffic (median fee
            # charged ~22k stroops when checked 27 Dec 2026): at the
            # 100-stroop minimum a payment queues past its timebounds and
            # the Horizon POST hangs until timeout, so the guarded payment
            # never lands. 100k stroops = 0.01 test XLM max per payment.
            base_fee=100_000,
        ).append_payment_op(
            destination=destination,
            asset=Asset.native(),
            amount=str(amount),
        )
        if memo:
            builder.add_text_memo(memo[:28])  # Stellar text memos cap at 28 bytes
        tx = builder.set_timeout(120).build()
        tx.sign(self.keypair)
        tx_hash = tx.hash_hex()
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = self.server.submit_transaction(tx)
                return response["hash"]
            except Exception as exc:  # timeouts included: tx may have landed
                last_error = exc
                # A timed-out POST does not mean failure. The hash is known
                # before submission, so ask Horizon directly.
                for _ in range(6):
                    time.sleep(5)
                    try:
                        landed = self.verify_transaction(tx_hash)
                    except NotFoundError:
                        continue
                    except Exception:
                        continue
                    if landed.get("successful"):
                        return tx_hash
                    raise RuntimeError(f"transaction {tx_hash} failed on-chain")
                # Not found after polling: resubmitting the identical signed
                # envelope is safe (same hash, same sequence number).
                if attempt == 2:
                    raise RuntimeError(
                        f"submission unconfirmed after retries (hash {tx_hash}): {last_error}"
                    ) from last_error
        raise RuntimeError("unreachable")

    def verify_transaction(self, tx_hash: str) -> dict:
        """Fetch a transaction back from Horizon -- independent proof it landed."""
        return self.server.transactions().transaction(tx_hash).call()
