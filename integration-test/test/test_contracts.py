"""
Compiles opshin contracts and runs them on the local devnet, i.e. evaluated by the
cardano-node itself (with the mainnet protocol version and cost models).
"""

import hashlib
from dataclasses import dataclass
from typing import Dict

import pytest
from ogmios.errors import ResponseError
from pycardano import (
    Address,
    MultiAsset,
    PlutusData,
    PlutusV3Script,
    Redeemer,
    TransactionBuilder,
    TransactionOutput,
    UTxO,
    Value,
    VerificationKeyHash,
    plutus_script_hash,
)

from opshin.builder import build
from opshin.compiler_config import OPT_O1_CONFIG, OPT_O2_CONFIG, OPT_O3_CONFIG
from opshin.ledger.api_v3 import TxOutRef

from devnet_utils import (
    CONTRACTS,
    NETWORK,
    TEST_CONTRACTS,
    Wallet,
    build_and_sign,
    submit,
)

# -O0 scripts exceed the maximum transaction size
OPT_LEVELS = {"O1": OPT_O1_CONFIG, "O2": OPT_O2_CONFIG, "O3": OPT_O3_CONFIG}
opt_levels = pytest.mark.parametrize("config", OPT_LEVELS.values(), ids=OPT_LEVELS)


@dataclass
class Unit(PlutusData):
    CONSTR_ID = 0


@dataclass
class WithdrawDatum(PlutusData):
    CONSTR_ID = 0
    pubkeyhash: bytes


@dataclass
class PayoutDatum(PlutusData):
    CONSTR_ID = 0
    beneficiary: bytes
    amount: Dict[bytes, Dict[bytes, int]]


def expect_failure(config, trace: str):
    """The node fails to evaluate the scripts of the transaction, with the trace if traces are kept"""
    match = (
        trace
        if not config.remove_trace
        else "Some scripts of the transactions terminated with error"
    )
    return pytest.raises(ResponseError, match=match)


def lock(context, wallet: Wallet, script: PlutusV3Script, datum, lovelace: int) -> UTxO:
    """Pays to the script with an inline datum, returns the created script output"""
    script_address = Address(plutus_script_hash(script), network=NETWORK)
    builder = TransactionBuilder(context)
    builder.add_input_address(wallet.address)
    builder.add_output(TransactionOutput(script_address, lovelace, datum=datum))
    tx = build_and_sign(builder, [wallet.signing_key], wallet.address)
    submit(context, tx, wallet.address)
    (utxo,) = [
        u
        for u in context.utxos(script_address)
        if u.input.transaction_id == tx.transaction_body.id
    ]
    return utxo


def spend(context, wallet: Wallet, script, utxo: UTxO, outputs=(), signers=()):
    builder = TransactionBuilder(context)
    builder.add_script_input(utxo, script=script, redeemer=Redeemer(Unit()))
    builder.add_input_address(wallet.address)
    for output in outputs:
        builder.add_output(output)
    builder.required_signers = [VerificationKeyHash(s.pubkeyhash) for s in signers]
    tx = build_and_sign(
        builder, [wallet.signing_key] + [s.signing_key for s in signers], wallet.address
    )
    submit(context, tx, wallet.address)
    return tx


@opt_levels
def test_gift(context, new_wallet, config):
    script = build(str(CONTRACTS / "gift.py"), config=config)
    owner, other = new_wallet(), new_wallet()
    utxo = lock(context, owner, script, WithdrawDatum(owner.pubkeyhash), 10_000_000)
    with expect_failure(config, "Required signature missing"):
        spend(context, other, script, utxo, signers=[other])
    spend(context, owner, script, utxo, signers=[owner])
    assert utxo not in context.utxos(utxo.output.address)


@opt_levels
def test_nft_minting_policy(context, new_wallet, config):
    policy = build(str(TEST_CONTRACTS / "one_shot_nft.py"), config=config)
    policy_id = plutus_script_hash(policy)
    wallet = new_wallet()

    def mint(amount: int):
        (utxo,) = context.utxos(wallet.address)
        ref = utxo.input
        name = hashlib.sha256(ref.transaction_id.payload + bytes([ref.index])).digest()
        minted = MultiAsset.from_primitive({policy_id.payload: {name: amount}})
        builder = TransactionBuilder(context)
        builder.add_input(utxo)
        builder.add_minting_script(
            policy, redeemer=Redeemer(TxOutRef(ref.transaction_id.payload, ref.index))
        )
        builder.mint = minted
        builder.add_output(TransactionOutput(wallet.address, Value(2_000_000, minted)))
        tx = build_and_sign(builder, [wallet.signing_key], wallet.address)
        submit(context, tx, wallet.address)
        return minted

    with expect_failure(config, "Minted one NFT"):
        mint(2)
    minted = mint(1)
    assert any(
        u.output.amount.multi_asset == minted for u in context.utxos(wallet.address)
    )


@opt_levels
def test_payout_with_builtin_value(context, new_wallet, config):
    script = build(str(TEST_CONTRACTS / "payout.py"), config=config)
    funder, beneficiary, spender = new_wallet(), new_wallet(), new_wallet()
    amount = 5_000_000
    utxo = lock(
        context,
        funder,
        script,
        PayoutDatum(beneficiary.pubkeyhash, {b"": {b"": amount}}),
        20_000_000,
    )
    with expect_failure(config, "Beneficiary is not paid enough"):
        spend(
            context,
            spender,
            script,
            utxo,
            outputs=[TransactionOutput(beneficiary.address, amount - 1)],
        )
    spend(
        context,
        spender,
        script,
        utxo,
        outputs=[TransactionOutput(beneficiary.address, amount)],
    )
    assert sum(u.output.amount.coin for u in context.utxos(beneficiary.address)) == (
        1000_000_000 + amount
    )
