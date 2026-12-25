#!opshin
"""
An m-of-n multisig: funds may be spent if at least `threshold` of the owners sign.

The redeemer names the signing owners by their (strictly increasing) indices in the list of
owners. The owners are converted to a builtin array (opshin.std.array, protocol version 11),
so each lookup costs the same, independent of the index.
"""

from opshin.prelude import *
from opshin.std.array import Array, to_array
from opshin.std.integrity import check_integrity


@dataclass
class MultisigDatum(PlutusData):
    CONSTR_ID = 0
    owners: List[PubKeyHash]
    threshold: int


def validator(context: ScriptContext) -> None:
    datum: MultisigDatum = own_datum_unsafe(context)
    check_integrity(datum)
    signer_indices: List[int] = context.redeemer
    owners: Array[PubKeyHash] = to_array(datum.owners)
    signatories = context.transaction.signatories
    previous = -1
    for index in signer_indices:
        assert previous < index < len(owners), "Invalid signer index"
        assert owners[index] in signatories, "Missing signature of an owner"
        previous = index
    assert len(signer_indices) >= datum.threshold, "Not enough signatures"
