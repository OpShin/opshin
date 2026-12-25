"""
Fixtures for tests against the local devnet (see ../README.md).
"""

import os

import pytest
from pycardano import (
    PaymentSigningKey,
    TransactionBuilder,
    TransactionOutput,
)

from devnet_utils import (
    DEVNET,
    NETWORK,
    DevnetChainContext,
    Wallet,
    build_and_sign,
    submit,
)


@pytest.fixture(scope="session")
def context() -> DevnetChainContext:
    return DevnetChainContext(
        os.environ.get("OGMIOS_HOST", "localhost"),
        int(os.environ.get("OGMIOS_PORT", "1337")),
        network=NETWORK,
    )


@pytest.fixture(scope="session")
def funder() -> Wallet:
    """The genesis funded key of the devnet (utxo2 is used by setup_governance.sh)"""
    return Wallet.from_signing_key(
        PaymentSigningKey.load(str(DEVNET / "utxo-keys" / "utxo1" / "utxo.skey"))
    )


@pytest.fixture
def new_wallet(context, funder):
    """Creates fresh wallets, funded with the given lovelace"""

    def create(lovelace: int = 1000_000_000) -> Wallet:
        wallet = Wallet.from_signing_key(PaymentSigningKey.generate())
        builder = TransactionBuilder(context)
        builder.add_input_address(funder.address)
        builder.add_output(TransactionOutput(wallet.address, lovelace))
        tx = build_and_sign(builder, [funder.signing_key], funder.address)
        submit(context, tx, wallet.address)
        return wallet

    return create
