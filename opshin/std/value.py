"""
Multi-asset values in the UPLC builtin representation (available from protocol version 11).

Values in the script context are PlutusData maps (``Value = Dict[bytes, Dict[bytes, int]]``).
Converting one with ``to_builtin_value`` costs time roughly linear in its size, but afterwards
lookups, unions and comparisons are single builtin calls instead of walks over nested lists.
This pays off as soon as a value takes part in a non-trivial operation, such as checking that
outputs contain at least the inputs.

``to_builtin_value`` fails for maps that are not in canonical form:
keys must be sorted, inner maps non-empty and quantities non-zero.
Builtin values can not be stored in PlutusData, convert them back with ``to_value``.
"""

from typing import Dict

from uplc.ast import (
    BuiltInFun,
    BuiltInFunEvalMap,
    BuiltinByteString,
    BuiltinInteger,
    BuiltinValue as UPLCBuiltinValue,
    PlutusByteString,
    PlutusInteger,
    PlutusMap,
)


def _builtin(fun: BuiltInFun, *args):
    return BuiltInFunEvalMap[fun](*args)


class BuiltinValue:
    """A multi-asset value in the UPLC builtin representation"""

    _value: UPLCBuiltinValue

    def __init__(self, value: UPLCBuiltinValue):
        if not isinstance(value, UPLCBuiltinValue):
            raise TypeError("value must be a uplc BuiltinValue")
        self._value = value

    def lookup_coin(self, policy_id: bytes, token_name: bytes) -> int:
        """The quantity of the given token (0 if it is not contained)"""
        return _builtin(
            BuiltInFun.LookupCoin,
            BuiltinByteString(policy_id),
            BuiltinByteString(token_name),
            self._value,
        ).value

    def insert_coin(
        self, policy_id: bytes, token_name: bytes, amount: int
    ) -> "BuiltinValue":
        """Sets the quantity of the given token (removes it if amount is 0)"""
        return BuiltinValue(
            _builtin(
                BuiltInFun.InsertCoin,
                BuiltinByteString(policy_id),
                BuiltinByteString(token_name),
                BuiltinInteger(amount),
                self._value,
            )
        )

    def contains(self, other: "BuiltinValue") -> bool:
        """Whether this value contains at least the tokens of other (fails for negative quantities)"""
        if not isinstance(other, BuiltinValue):
            raise TypeError("Can only check containment of a BuiltinValue")
        return _builtin(BuiltInFun.ValueContains, self._value, other._value).value

    def scale(self, factor: int) -> "BuiltinValue":
        """Multiplies all quantities by factor"""
        return BuiltinValue(
            _builtin(BuiltInFun.ScaleValue, BuiltinInteger(factor), self._value)
        )

    def to_value(self) -> Dict[bytes, Dict[bytes, int]]:
        """The PlutusData representation (canonical: sorted, without zero quantities)"""
        return self._value.as_dict()

    def __add__(self, other: "BuiltinValue") -> "BuiltinValue":
        if not isinstance(other, BuiltinValue):
            return NotImplemented
        return BuiltinValue(_builtin(BuiltInFun.UnionValue, self._value, other._value))

    def __sub__(self, other: "BuiltinValue") -> "BuiltinValue":
        if not isinstance(other, BuiltinValue):
            return NotImplemented
        return self + other.scale(-1)

    def __mul__(self, other: int) -> "BuiltinValue":
        if not isinstance(other, int) or isinstance(other, bool):
            return NotImplemented
        return self.scale(other)

    def __rmul__(self, other: int) -> "BuiltinValue":
        return self.__mul__(other)

    def __neg__(self) -> "BuiltinValue":
        return self.scale(-1)

    def __pos__(self) -> "BuiltinValue":
        return self

    def __eq__(self, other) -> bool:
        if not isinstance(other, BuiltinValue):
            raise TypeError("Can only compare BuiltinValue with BuiltinValue")
        return self._value == other._value

    def __ne__(self, other) -> bool:
        return not self == other

    def __ge__(self, other: "BuiltinValue") -> bool:
        return self.contains(other)

    def __le__(self, other: "BuiltinValue") -> bool:
        if not isinstance(other, BuiltinValue):
            return NotImplemented
        return other.contains(self)

    def __repr__(self) -> str:
        return str(self.to_value())


def to_builtin_value(value: Dict[bytes, Dict[bytes, int]]) -> BuiltinValue:
    """Converts a value in PlutusData representation, fails if it is not canonical"""
    data = PlutusMap(
        [
            (
                PlutusByteString(policy_id),
                PlutusMap(
                    [(PlutusByteString(t), PlutusInteger(q)) for t, q in tokens.items()]
                ),
            )
            for policy_id, tokens in value.items()
        ]
    )
    return BuiltinValue(_builtin(BuiltInFun.UnValueData, data))
