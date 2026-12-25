#!opshin
"""
Funds may be withdrawn with an RSA signature of the key in the datum.

The signed message is the hash of the spent output reference, so a signature can not be
reused for other outputs. Verification uses the exp_mod_integer builtin (protocol version 11).

The modulus and the signature are big-endian bytestrings: integers in datums and redeemers
are limited to 64 bytes, bytestrings can be longer (encoded in chunks of 64 bytes).

Note: for simplicity, the hash is signed without padding ("textbook RSA"). Real applications
should verify a padded signature (e.g. RSASSA-PKCS1-v1_5).
"""

from hashlib import sha256

from opshin.prelude import *
from opshin.std.builtins import (
    byte_string_to_integer,
    exp_mod_integer,
    integer_to_byte_string,
)
from opshin.std.integrity import check_integrity


@dataclass
class RSAPublicKey(PlutusData):
    CONSTR_ID = 0
    # big-endian
    modulus: bytes
    exponent: int


def signed_message(ref: TxOutRef) -> int:
    """The message to sign for spending the output: sha256(tx id + index as 8 bytes)"""
    digest = sha256(ref.id + integer_to_byte_string(True, 8, ref.idx)).digest()
    return byte_string_to_integer(True, digest)


def validator(context: ScriptContext) -> None:
    key: RSAPublicKey = own_datum_unsafe(context)
    check_integrity(key)
    # big-endian
    signature: bytes = context.redeemer
    purpose: Spending = context.purpose
    message = signed_message(purpose.tx_out_ref)
    modulus = byte_string_to_integer(True, key.modulus)
    assert (
        exp_mod_integer(byte_string_to_integer(True, signature), key.exponent, modulus)
        == message
    ), "Invalid signature"
