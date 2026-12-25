#!opshin
"""
Funds may be spent by anyone, provided that the beneficiary is paid at least the amount
(of ada and tokens) in the datum.

Uses the builtin value type (opshin.std.value, protocol version 11): summing and comparing
values is much cheaper than with values as dictionaries.
"""

from opshin.prelude import *
from opshin.std.value import BuiltinValue, to_builtin_value
from opshin.std.integrity import check_integrity


@dataclass
class PayoutDatum(PlutusData):
    CONSTR_ID = 0
    beneficiary: PubKeyHash
    amount: Value


def validator(context: ScriptContext) -> None:
    datum: PayoutDatum = own_datum_unsafe(context)
    check_integrity(datum)
    beneficiary = PubKeyCredential(datum.beneficiary)
    no_value: Value = {}
    paid = to_builtin_value(no_value)
    for output in context.transaction.outputs:
        if output.address.payment_credential == beneficiary:
            paid = paid + to_builtin_value(output.value)
    assert paid >= to_builtin_value(datum.amount), "Beneficiary is not paid enough"
