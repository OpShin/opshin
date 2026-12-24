"""
Tests for the opt-in builtin value type (opshin.std.value)
"""

import hypothesis
import pytest
from hypothesis import given, strategies as st

from opshin import CompilerError
from opshin.std.value import to_builtin_value
from tests.test_std.test_bls12_381 import eval_python_value
from tests import PLUTUS_VM_PROFILE
from tests.utils import eval_uplc, eval_uplc_raw, eval_uplc_value
from uplc.ast import PlutusByteString, PlutusInteger, PlutusList, PlutusMap

hypothesis.settings.load_profile(PLUTUS_VM_PROFILE)

HEADER = """
from typing import Dict, List
from opshin.prelude import *
from opshin.std.value import BuiltinValue, to_builtin_value
"""

KEYS = [b"", b"a", b"b", b"\xff" * 28]


def canonical(d):
    """Sorted, without zero quantities and empty inner maps"""
    res = {}
    for p in sorted(d):
        inner = {t: q for t, q in sorted(d[p].items()) if q != 0}
        if inner:
            res[p] = inner
    return res


values = st.dictionaries(
    st.sampled_from(KEYS),
    st.dictionaries(st.sampled_from(KEYS), st.integers(-(2**64), 2**64)),
).map(canonical)
positive_values = st.dictionaries(
    st.sampled_from(KEYS),
    st.dictionaries(st.sampled_from(KEYS), st.integers(1, 2**64)),
).map(canonical)


def py_union(a, b, k=1):
    res = {p: dict(i) for p, i in a.items()}
    for p, inner in b.items():
        for t, q in inner.items():
            res.setdefault(p, {})
            res[p][t] = res[p].get(t, 0) + k * q
    return canonical(res)


def py_contains(a, b):
    return all(q <= a.get(p, {}).get(t, 0) for p, i in b.items() for t, q in i.items())


def to_py(d):
    """Converts PlutusData results to Python values"""
    if isinstance(d, (PlutusInteger, PlutusByteString)):
        return d.value
    if isinstance(d, PlutusList):
        return [to_py(x) for x in d.value]
    if isinstance(d, PlutusMap):
        return {to_py(k): to_py(v) for k, v in d.value.items()}
    raise NotImplementedError(d)


def norm(x):
    """Normalizes Python results to the shape of converted PlutusData results"""
    if isinstance(x, bool):
        return int(x)
    if isinstance(x, str):
        return x.encode()
    if isinstance(x, list):
        return [norm(y) for y in x]
    if isinstance(x, dict):
        return {norm(k): norm(v) for k, v in x.items()}
    return x


def eval_both(source_code: str, *args):
    python_result = norm(eval_python_value(source_code, *args))
    uplc_result = to_py(eval_uplc(source_code, *args))
    assert python_result == uplc_result
    return python_result


@given(a=values, b=values, k=st.integers(-3, 3))
def test_arithmetic(a, b, k):
    source_code = HEADER + """
def validator(a: Value, b: Value, k: int) -> List[Value]:
    va = to_builtin_value(a)
    vb = to_builtin_value(b)
    return [(va + vb).to_value(), (va - vb).to_value(), (k * va).to_value(), (vb * k).to_value(), (-va).to_value(), (+va).to_value()]
"""
    res = eval_both(source_code, a, b, k)
    assert res == [
        py_union(a, b),
        py_union(a, b, -1),
        py_union({}, a, k),
        py_union({}, b, k),
        py_union({}, a, -1),
        a,
    ]


@given(a=positive_values, b=positive_values)
def test_comparisons(a, b):
    source_code = HEADER + """
def validator(a: Value, b: Value) -> List[bool]:
    va = to_builtin_value(a)
    vb = to_builtin_value(b)
    return [va >= vb, va <= vb, va == vb, va != vb, va.contains(vb)]
"""
    res = eval_both(source_code, a, b)
    assert res == [
        py_contains(a, b),
        py_contains(b, a),
        a == b,
        a != b,
        py_contains(a, b),
    ]


@given(a=values, p=st.sampled_from(KEYS), t=st.sampled_from(KEYS), q=st.integers(-5, 5))
def test_lookup_insert(a, p, t, q):
    source_code = HEADER + """
def validator(a: Value, p: bytes, t: bytes, q: int) -> List[int]:
    va = to_builtin_value(a)
    vb = va.insert_coin(p, t, q)
    return [va.lookup_coin(p, t), vb.lookup_coin(p, t), len(vb.to_value()), len(va.scale(0).to_value())]
"""
    res = eval_both(source_code, a, p, t, q)
    inserted = canonical({**a, p: {**a.get(p, {}), t: q}})
    assert res == [a.get(p, {}).get(t, 0), q, len(inserted), 0]


@given(a=values)
def test_str(a):
    source_code = HEADER + """
def validator(a: Value) -> str:
    return str(to_builtin_value(a))
"""
    assert eval_both(source_code, a) == str(a).encode()


def test_contains_negative_fails():
    source_code = HEADER + """
def validator(a: Value, b: Value) -> bool:
    return to_builtin_value(a) >= to_builtin_value(b)
"""
    a, b = {b"": {b"": -1}}, {b"": {b"": 1}}
    with pytest.raises(ValueError):
        eval_python_value(source_code, a, b)
    assert isinstance(eval_uplc_raw(source_code, a, b).result, Exception)


@pytest.mark.parametrize(
    "value",
    [
        {b"b": {b"": 1}, b"a": {b"": 1}},  # unsorted policies
        {b"a": {b"b": 1, b"a": 1}},  # unsorted tokens
        {b"a": {}},  # empty inner map
        {b"a": {b"": 0}},  # zero quantity
        {b"a" * 33: {b"": 1}},  # key too long
    ],
)
def test_to_builtin_value_non_canonical_fails(value):
    source_code = HEADER + """
def validator(a: Value) -> int:
    return to_builtin_value(a).lookup_coin(b"", b"")
"""
    with pytest.raises(ValueError):
        to_builtin_value(value)
    assert isinstance(eval_uplc_raw(source_code, value).result, Exception)


def test_no_data_representation():
    for source_code in [
        HEADER + """
@dataclass
class D(PlutusData):
    CONSTR_ID = 0
    a: Dict[bytes, BuiltinValue]

def validator(x: int) -> int:
    return x
""",
        HEADER + """
def validator(x: Value) -> BuiltinValue:
    return to_builtin_value(x)
""",
    ]:
        with pytest.raises(CompilerError, match="Plutus ?Data"):
            eval_uplc_value(source_code, {b"": {b"": 1}})
