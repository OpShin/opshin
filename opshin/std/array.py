"""
Arrays (the UPLC builtin array type, available from protocol version 11).

Lists remain the default sequence type in OpShin. Converting a list to an array with
``to_array`` costs time linear in the length of the list, but afterwards accessing any
element costs the same, independent of its position. This pays off for long lists that
are accessed at many positions. (Accessing single positions of a list is already cheap,
as it uses the dropList builtin.)

Arrays are immutable and support ``len(a)`` and ``a[i]`` (negative indices count from the end).
They can not be iterated over or stored in PlutusData; convert them back with ``to_list``.
"""

from typing import Generic, List, TypeVar

T = TypeVar("T")


class Array(Generic[T]):
    """An immutable array with constant-time index access"""

    def __init__(self, values: List[T]):
        self._values = tuple(values)

    def __getitem__(self, index: int) -> T:
        if not isinstance(index, int) or isinstance(index, bool):
            raise TypeError("Array indices must be integers")
        return self._values[index]

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:
        return repr(list(self._values))


def to_array(xs: List[T]) -> Array[T]:
    """Converts a list to an array"""
    return Array(xs)


def to_list(a: Array[T]) -> List[T]:
    """Converts an array to a list"""
    return list(a._values)
