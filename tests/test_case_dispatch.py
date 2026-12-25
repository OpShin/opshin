"""
if/elif chains of isinstance checks compile to a single case on the constructor id
"""

import hypothesis
from hypothesis import given, strategies as st
from uplc.ast import PlutusByteString, PlutusConstr, PlutusInteger

from tests import PLUTUS_VM_PROFILE
from tests.utils import DEFAULT_TEST_CONFIG, eval_uplc_raw

hypothesis.settings.load_profile(PLUTUS_VM_PROFILE)

CLASSES = {
    0: ("A", "x: int", PlutusConstr(0, [PlutusInteger(5)]), "d.x"),
    1: ("B", "y: bytes", PlutusConstr(1, [PlutusByteString(b"abc")]), "len(d.y)"),
    2: ("C", "pass", PlutusConstr(2, []), "100"),
    3: ("D", "z: int", PlutusConstr(3, [PlutusInteger(9)]), "d.z * 2"),
}


def source(ids, order, with_else, constr_ids=None):
    constr_ids = constr_ids or {i: i for i in CLASSES}
    header = "from opshin.prelude import *\n"
    for i in ids:
        name, field, _, _ = CLASSES[i]
        header += f"\n@dataclass\nclass {name}(PlutusData):\n    CONSTR_ID = {constr_ids[i]}\n    {field}\n"
    union = ", ".join(CLASSES[i][0] for i in ids)
    body = f"\ndef validator(d: Union[{union}]) -> int:\n    r = 1\n"
    for k, i in enumerate(order):
        name, _, _, expr = CLASSES[i]
        body += f"    {'if' if k == 0 else 'elif'} isinstance(d, {name}):\n        r = {expr}\n"
    if with_else:
        body += "    else:\n        r = 42\n"
    return header + body + "    return r + 10\n"


def outcome(res):
    return "error" if isinstance(res.result, Exception) else res.result.value


@given(data=st.data())
# each example compiles up to 8 contracts, the time per example is not under test
@hypothesis.settings(deadline=None, max_examples=50)
def test_isinstance_chain_matches_if_chain(data):
    ids = sorted(data.draw(st.sets(st.sampled_from(sorted(CLASSES)), min_size=2)))
    order = data.draw(st.permutations(ids))
    order = order[: data.draw(st.integers(2, len(order)))]
    with_else = data.draw(st.booleans())
    src = source(ids, order, with_else)
    for i in ids:
        value = CLASSES[i][2]
        with_case = eval_uplc_raw(src, value)
        without = eval_uplc_raw(
            src, value, config=DEFAULT_TEST_CONFIG.update(case_builtins=False)
        )
        assert outcome(with_case) == outcome(without), (src, i)


def test_isinstance_chain_unknown_constructor_fails():
    # constructors outside the union fail instead of reaching the else branch
    src = source([0, 1, 2], [0, 1], True)
    for c in (3, 7):
        assert isinstance(eval_uplc_raw(src, PlutusConstr(c, [])).result, Exception)
    assert eval_uplc_raw(src, PlutusConstr(2, [])).result.value == 52


def test_isinstance_chain_sparse_ids_fall_back():
    # case needs one branch per id, sparse ids keep the if chain (and its else semantics)
    src = source([0, 1, 2], [0, 1], True, constr_ids={0: 0, 1: 100, 2: 1000})
    values = [
        PlutusConstr(0, [PlutusInteger(5)]),
        PlutusConstr(100, [PlutusByteString(b"ab")]),
        PlutusConstr(1000, []),
    ]
    for v in values:
        with_case = eval_uplc_raw(src, v)
        without = eval_uplc_raw(
            src, v, config=DEFAULT_TEST_CONFIG.update(case_builtins=False)
        )
        assert outcome(with_case) == outcome(without)
    assert eval_uplc_raw(src, values[2]).result.value == 52
