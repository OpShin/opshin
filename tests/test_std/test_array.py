"""
Tests for the opt-in builtin array type (opshin.std.array)
"""

import hypothesis
import pytest
from hypothesis import given, strategies as st

from opshin import CompilerError
from tests.test_std.test_bls12_381 import eval_python_value
from tests.test_std.test_value import eval_both
from tests import PLUTUS_VM_PROFILE
from tests.utils import eval_uplc_raw, eval_uplc_value

hypothesis.settings.load_profile(PLUTUS_VM_PROFILE)

HEADER = """
from typing import Dict, List
from opshin.prelude import *
from opshin.std.array import Array, to_array, to_list
"""


@given(xs=st.lists(st.integers(), max_size=20), i=st.integers(-25, 25))
def test_index(xs, i):
    source_code = HEADER + """
def validator(xs: List[int], i: int) -> int:
    a: Array[int] = to_array(xs)
    return a[i]
"""
    if -len(xs) <= i < len(xs):
        assert eval_both(source_code, xs, i) == xs[i]
    else:
        with pytest.raises(IndexError):
            eval_python_value(source_code, xs, i)
        assert isinstance(eval_uplc_raw(source_code, xs, i).result, Exception)


@given(xs=st.lists(st.binary(max_size=4), min_size=4, max_size=20))
def test_constant_index(xs):
    source_code = HEADER + """
def validator(xs: List[bytes]) -> bytes:
    a = to_array(xs)
    return a[0] + a[3] + a[-1]
"""
    assert eval_both(source_code, xs) == xs[0] + xs[3] + xs[-1]


@given(xs=st.lists(st.integers(), max_size=20))
def test_len_and_roundtrip(xs):
    source_code = HEADER + """
def validator(xs: List[int]) -> int:
    a = to_array(xs)
    assert to_list(a) == xs
    return len(a)
"""
    assert eval_both(source_code, xs) == len(xs)


@given(xs=st.lists(st.integers(), max_size=10))
def test_str(xs):
    source_code = HEADER + """
def validator(xs: List[int]) -> str:
    return str(to_array(xs))
"""
    assert eval_both(source_code, xs) == str(xs).encode()


def test_array_in_functions_and_lists():
    source_code = HEADER + """
def make(xs: List[int]) -> Array[int]:
    return to_array(xs)

def second(a: Array[int]) -> int:
    return a[1]

def validator(xs: List[int]) -> int:
    arrays: List[Array[int]] = [make(xs), to_array([7, 8])]
    empty: List[Array[int]] = []
    return second(arrays[0]) * 10 + second(arrays[1]) + len(empty)
"""
    assert eval_both(source_code, [1, 2, 3]) == 28


def test_array_of_data():
    source_code = HEADER + """
def validator(xs: List[Anything]) -> int:
    a = to_array(xs)
    return len(a)
"""
    assert eval_uplc_value(source_code, [1, b"", [2]]) == 3


@pytest.mark.parametrize(
    "body,error",
    [
        ("    a: Array = to_array(xs)\n    return 0", "Array[<element type>]"),
        ("    return len(to_array(xs)[1:])", "do not support slicing"),
        ("    return to_array(xs)[b'']", "Array indices must be integers"),
        ("    return len(to_array(to_array(xs)))", "'to_array' expects a list"),
        ("    return len(to_list(xs))", "'to_list' expects an array"),
        (
            "    s = 0\n    for x in to_array(xs):\n        s += x\n    return s",
            "loops over non-list",
        ),
    ],
)
def test_invalid_usage(body, error):
    source_code = HEADER + "\ndef validator(xs: List[int]) -> int:\n" + body + "\n"
    with pytest.raises(CompilerError, match=error.replace("[", r"\[")):
        eval_uplc_value(source_code, [1, 2])


def test_no_data_representation():
    for source_code in [
        HEADER + """
@dataclass
class D(PlutusData):
    CONSTR_ID = 0
    a: List[Array[int]]

def validator(x: int) -> int:
    return x
""",
        HEADER + """
def validator(x: Array[int]) -> int:
    return len(x)
""",
        HEADER + """
def validator(x: List[int]) -> Array[int]:
    return to_array(x)
""",
    ]:
        with pytest.raises(CompilerError, match="Plutus ?Data"):
            eval_uplc_value(source_code, [1])


def test_import_required():
    source_code = """
from typing import List

def validator(x: List[int]) -> int:
    a: Array[int] = x
    return 0
"""
    with pytest.raises(CompilerError):
        eval_uplc_value(source_code, [1])
