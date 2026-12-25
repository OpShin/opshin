"""
Helpers for tests against the local devnet (see ../README.md).
"""

import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List

from ogmios.datatypes import Address as OgmiosAddress
from pycardano import (
    Address,
    Network,
    OgmiosV6ChainContext,
    PaymentSigningKey,
    PaymentVerificationKey,
    Transaction,
    TransactionBuilder,
    UTxO,
)

# compiling at -O1 needs a deep recursion (as the opshin CLI sets it)
sys.setrecursionlimit(max(sys.getrecursionlimit(), 10000))

ROOT = Path(__file__).parent.parent
DEVNET = ROOT / "devnet" / "env"
CONTRACTS = ROOT.parent / "examples" / "smart_contracts"
TEST_CONTRACTS = Path(__file__).parent / "contracts"
NETWORK = Network.TESTNET
CONFIRMATION_TIMEOUT = 60
# Validity end of transactions in slots after the tip. pycardano's default (10000 slots) is
# beyond the devnet's horizon (the slots the node can convert to times, 3k/f = 120 slots ahead)
TTL_OFFSET = 100


class DevnetChainContext(OgmiosV6ChainContext):
    """
    Ogmios chain context without pycardano's utxo cache: on the devnet (a block every ~0.2s),
    the cache (keyed by the chain tip, which is itself cached) returned already spent outputs
    in stress tests (~1 in 50 transactions), and transactions spending them are rejected.
    """

    def _utxos(self, address: str) -> List[UTxO]:
        return self._utxos_ogmios(OgmiosAddress(address=address))


@dataclass
class Wallet:
    signing_key: PaymentSigningKey
    verification_key: PaymentVerificationKey
    address: Address

    @classmethod
    def from_signing_key(cls, signing_key: PaymentSigningKey) -> "Wallet":
        verification_key = PaymentVerificationKey.from_signing_key(signing_key)
        return cls(
            signing_key,
            verification_key,
            Address(verification_key.hash(), network=NETWORK),
        )

    @property
    def pubkeyhash(self) -> bytes:
        return self.verification_key.hash().payload


def submit(context: OgmiosV6ChainContext, tx: Transaction, address: Address):
    """Submits the transaction and waits until one of its outputs at the address is on chain"""
    context.submit_tx(tx)
    tx_id = tx.transaction_body.id
    deadline = time.time() + CONFIRMATION_TIMEOUT
    while time.time() < deadline:
        if any(u.input.transaction_id == tx_id for u in context.utxos(address)):
            return
        time.sleep(0.5)
    raise TimeoutError(f"transaction {tx_id} was not confirmed")


def build_and_sign(builder: TransactionBuilder, signers: list, change_address: Address):
    """TransactionBuilder.build_and_sign with a validity end the devnet can handle"""
    return builder.build_and_sign(
        signers, change_address=change_address, auto_ttl_offset=TTL_OFFSET
    )
