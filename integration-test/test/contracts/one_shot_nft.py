#!opshin
"""
Mints a single NFT whose name is derived from an output reference spent by the transaction,
so it can only be minted once.
(Like examples/smart_contracts/nft_minting_policy.py, but with a name of at most 32 bytes.)
"""

from hashlib import sha256

from opshin.prelude import *


def derive_nft_name(ref: TxOutRef) -> TokenName:
    assert ref.idx < 256, "TxOutRef idx too large"
    return sha256(ref.id + bytes([ref.idx])).digest()


def validator(context: ScriptContext) -> None:
    purpose = context.purpose
    if isinstance(purpose, Minting):
        own_symbol = purpose.policy_id
    else:
        assert False, "Invalid purpose"

    initial_spend: TxOutRef = context.redeemer
    minted_names = context.transaction.mint[own_symbol].items()
    assert len(minted_names) == 1, "Minted more than one NFT name"
    minted_nft_name, minted_nft_amount = minted_names[0]

    assert minted_nft_amount == 1, "Minted one NFT"
    assert minted_nft_name == derive_nft_name(
        initial_spend
    ), "Minted NFT name does not match derived name"

    assert any(
        [initial_spend == inp.out_ref for inp in context.transaction.inputs]
    ), "Initial spent is not spent"
