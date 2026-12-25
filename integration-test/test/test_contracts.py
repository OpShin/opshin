"""
Compiles opshin contracts and runs them on the local devnet, i.e. evaluated by the
cardano-node itself (with the mainnet protocol version and cost models).
"""

import hashlib
import secrets
from dataclasses import dataclass
from typing import Dict, List

import pytest
from ogmios.errors import ResponseError
from pycardano.serialization import ByteString
from pycardano import (
    Address,
    MultiAsset,
    PlutusData,
    PlutusV3Script,
    Redeemer,
    TransactionBuilder,
    TransactionInput,
    TransactionOutput,
    UTxO,
    Value,
    VerificationKeyHash,
    plutus_script_hash,
)

from opshin.builder import build
from opshin.compiler_config import OPT_O1_CONFIG, OPT_O2_CONFIG, OPT_O3_CONFIG
from opshin.ledger.api_v3 import TxOutRef
from opshin.std.builtins import (
    bls12_381_g1_compress,
    bls12_381_g1_hash_to_group,
    bls12_381_g1_multi_scalar_mul,
)

from devnet_utils import (
    CONTRACTS,
    NETWORK,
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
class MultisigDatum(PlutusData):
    CONSTR_ID = 0
    owners: List[bytes]
    threshold: int


@dataclass
class RSAPublicKey(PlutusData):
    CONSTR_ID = 0
    # bytestrings in datums with more than 64 bytes need ByteString (encoded in chunks)
    modulus: ByteString
    exponent: int


@dataclass
class CommitmentDatum(PlutusData):
    CONSTR_ID = 0
    commitment: bytes
    beneficiary: bytes


@dataclass
class EscrowDatum(PlutusData):
    CONSTR_ID = 0
    buyer: bytes
    seller: bytes
    arbiter: bytes
    price: int


@dataclass
class Complete(PlutusData):
    CONSTR_ID = 0


@dataclass
class Refund(PlutusData):
    CONSTR_ID = 1


@dataclass
class Arbitrate(PlutusData):
    CONSTR_ID = 2
    shares: List[int]


@dataclass
class UnknownAction(PlutusData):
    CONSTR_ID = 3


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


def spend(
    context, wallet: Wallet, script, utxo: UTxO, outputs=(), signers=(), redeemer=Unit()
):
    builder = TransactionBuilder(context)
    builder.add_script_input(utxo, script=script, redeemer=Redeemer(redeemer))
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
    policy = build(str(CONTRACTS / "nft_minting_policy.py"), config=config)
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
    script = build(str(CONTRACTS / "value_payout.py"), config=config)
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


@opt_levels
def test_array_multisig(context, new_wallet, config):
    script = build(str(CONTRACTS / "array_multisig.py"), config=config)
    owners = [new_wallet() for _ in range(3)]
    datum = MultisigDatum([o.pubkeyhash for o in owners], 2)
    utxo = lock(context, owners[0], script, datum, 10_000_000)
    with expect_failure(config, "Not enough signatures"):
        spend(context, owners[0], script, utxo, signers=[owners[0]], redeemer=[0])
    with expect_failure(config, "Missing signature of an owner"):
        spend(context, owners[0], script, utxo, signers=[owners[0]], redeemer=[0, 2])
    with expect_failure(config, "Invalid signer index"):
        spend(context, owners[0], script, utxo, signers=owners, redeemer=[0, 0])
    spend(
        context,
        owners[0],
        script,
        utxo,
        signers=[owners[0], owners[2]],
        redeemer=[0, 2],
    )


def is_probable_prime(n: int) -> bool:
    """Miller-Rabin with 40 random bases"""
    if n < 4:
        return n in (2, 3)
    d, r = n - 1, 0
    while d % 2 == 0:
        d, r = d // 2, r + 1
    for _ in range(40):
        x = pow(secrets.randbelow(n - 3) + 2, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def random_prime(bits: int) -> int:
    while True:
        p = secrets.randbits(bits) | (1 << (bits - 1)) | 1
        if is_probable_prime(p):
            return p


def to_bytes(x: int) -> bytes:
    """Big-endian, minimal length"""
    return x.to_bytes((x.bit_length() + 7) // 8, "big")


def rsa_message(ref) -> int:
    """The message signed to spend an output, see examples/smart_contracts/rsa_withdrawal.py"""
    digest = hashlib.sha256(ref.transaction_id.payload + ref.index.to_bytes(8, "big"))
    return int.from_bytes(digest.digest(), "big")


@opt_levels
def test_rsa_withdrawal(context, new_wallet, config):
    script = build(str(CONTRACTS / "rsa_withdrawal.py"), config=config)
    e = 65537
    while True:
        p, q = random_prime(1024), random_prime(1024)
        if p != q and (p - 1) * (q - 1) % e != 0:
            break
    n, d = p * q, pow(e, -1, (p - 1) * (q - 1))

    def sign(message: int) -> ByteString:
        return ByteString(to_bytes(pow(message, d, n)))

    wallet = new_wallet()
    utxo = lock(
        context, wallet, script, RSAPublicKey(ByteString(to_bytes(n)), e), 10_000_000
    )
    other = TransactionInput(utxo.input.transaction_id, utxo.input.index + 1)
    with expect_failure(config, "Invalid signature"):
        # a signature for a different output
        spend(context, wallet, script, utxo, redeemer=sign(rsa_message(other)))
    spend(context, wallet, script, utxo, redeemer=sign(rsa_message(utxo.input)))


def pedersen_commitment(values: List[int]) -> bytes:
    """See examples/smart_contracts/bls_commitment.py"""
    generators = [
        bls12_381_g1_hash_to_group(i.to_bytes(8, "big"), b"OPSHIN_PEDERSEN_EXAMPLE")
        for i in range(len(values))
    ]
    return bls12_381_g1_compress(bls12_381_g1_multi_scalar_mul(values, generators))


@opt_levels
def test_bls_commitment(context, new_wallet, config):
    script = build(str(CONTRACTS / "bls_commitment.py"), config=config)
    beneficiary, other = new_wallet(), new_wallet()
    # committed values and a random blinding factor
    opening = [42, 7, secrets.randbits(255)]
    datum = CommitmentDatum(pedersen_commitment(opening), beneficiary.pubkeyhash)
    utxo = lock(context, beneficiary, script, datum, 10_000_000)
    with expect_failure(config, "Not signed by beneficiary"):
        spend(context, other, script, utxo, signers=[other], redeemer=opening)
    with expect_failure(config, "Opening does not match the commitment"):
        wrong = [43] + opening[1:]
        spend(context, beneficiary, script, utxo, signers=[beneficiary], redeemer=wrong)
    spend(context, beneficiary, script, utxo, signers=[beneficiary], redeemer=opening)


@opt_levels
def test_escrow(context, new_wallet, config):
    """
    The isinstance dispatch on the action compiles to a case on the constructor id and the
    destructuring of the shares to a case per element (see examples/smart_contracts/escrow.py)
    """
    script = build(str(CONTRACTS / "escrow.py"), config=config)
    buyer, seller, arbiter = new_wallet(), new_wallet(), new_wallet()
    price = 10_000_000
    datum = EscrowDatum(buyer.pubkeyhash, seller.pubkeyhash, arbiter.pubkeyhash, price)

    def pay(wallet: Wallet, lovelace: int):
        return TransactionOutput(wallet.address, lovelace)

    utxo = lock(context, buyer, script, datum, price)
    # constructor ids outside of the union fail in the case on the constructor id (without
    # case, opshin would treat the action as the last union member, Arbitrate)
    with pytest.raises(
        ResponseError,
        match="'case 3' is out of bounds for the given number of branches",
    ):
        spend(
            context,
            buyer,
            script,
            utxo,
            outputs=[pay(seller, price)],
            signers=[buyer],
            redeemer=UnknownAction(),
        )
    with expect_failure(config, "Seller is not paid"):
        spend(
            context,
            buyer,
            script,
            utxo,
            outputs=[pay(seller, price - 1)],
            signers=[buyer],
            redeemer=Complete(),
        )
    with expect_failure(config, "Arbiter must sign"):
        spend(
            context,
            buyer,
            script,
            utxo,
            outputs=[pay(buyer, price)],
            signers=[buyer],
            redeemer=Arbitrate([price, 0]),
        )
    # destructuring checks the number of shares
    for shares, trace in (
        ([2_000_000, 3_000_000, 5_000_000], "too many values to unpack"),
        ([price], "not enough values to unpack"),
    ):
        with expect_failure(config, trace):
            spend(
                context,
                arbiter,
                script,
                utxo,
                outputs=[pay(buyer, price)],
                signers=[arbiter],
                redeemer=Arbitrate(shares),
            )
    spend(
        context,
        buyer,
        script,
        utxo,
        outputs=[pay(seller, price)],
        signers=[buyer],
        redeemer=Complete(),
    )

    utxo = lock(context, buyer, script, datum, price)
    spend(
        context,
        seller,
        script,
        utxo,
        outputs=[pay(buyer, price)],
        signers=[seller],
        redeemer=Refund(),
    )

    utxo = lock(context, buyer, script, datum, price)
    spend(
        context,
        arbiter,
        script,
        utxo,
        outputs=[pay(buyer, 3_000_000), pay(seller, 7_000_000)],
        signers=[arbiter],
        redeemer=Arbitrate([3_000_000, 7_000_000]),
    )
