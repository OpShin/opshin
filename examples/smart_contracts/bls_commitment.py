#!opshin
"""
Funds are locked with a Pedersen commitment to some values and may be withdrawn by the
beneficiary by revealing the committed values ("opening" the commitment).

The commitment is C = v_0 * G_0 + ... + v_n * G_n in the G1 group of BLS12-381, where the
generators G_i are derived by hashing to the group and the last value is a random blinding
factor (so the commitment reveals nothing about the values before they are opened).
Checking an opening takes a single bls12_381_g1_multi_scalar_mul (protocol version 11).
"""

from opshin.prelude import *
from opshin.std.builtins import *
from opshin.std.bls12_381 import BLS12381G1Element
from opshin.std.integrity import check_integrity


@dataclass
class CommitmentDatum(PlutusData):
    CONSTR_ID = 0
    # compressed G1 point
    commitment: bytes
    beneficiary: PubKeyHash


def generator(index: int) -> BLS12381G1Element:
    """The i-th generator of the commitment scheme"""
    return bls12_381_g1_hash_to_group(
        integer_to_byte_string(True, 8, index), b"OPSHIN_PEDERSEN_EXAMPLE"
    )


def commit(values: List[int]) -> BLS12381G1Element:
    return bls12_381_g1_multi_scalar_mul(
        values, [generator(i) for i in range(len(values))]
    )


def validator(context: ScriptContext) -> None:
    datum: CommitmentDatum = own_datum_unsafe(context)
    check_integrity(datum)
    opening: List[int] = context.redeemer
    assert (
        datum.beneficiary in context.transaction.signatories
    ), "Not signed by beneficiary"
    assert bls12_381_g1_equal(
        commit(opening), bls12_381_g1_uncompress(datum.commitment)
    ), "Opening does not match the commitment"
