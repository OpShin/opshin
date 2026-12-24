"""
Tests for functions implemented in raw UPLC (@wraps_uplc)
"""

import importlib
import pathlib
import sys
import tempfile
import uuid

import hypothesis
import pytest
from hypothesis import given, strategies as st

from opshin import CompilerError
from opshin.bridge import wraps_uplc
from opshin.prelude import Anything
from pycardano import RawPlutusData
from tests import PLUTUS_VM_PROFILE
from tests.utils import eval_uplc_raw, eval_uplc_value

hypothesis.settings.load_profile(PLUTUS_VM_PROFILE)

SUM_LIST = """
-- sum of a list of integers
(lam xs
  [ (lam f [f f xs])
    (lam self (lam l
      (force [(force (force (builtin chooseList))) l
        (delay (con integer 0))
        (delay [(builtin addInteger) [(force (builtin headList)) l] [self self [(force (builtin tailList)) l]]])])))
  ])
"""

CONTRACT = """
from typing import Dict, List
from opshin.prelude import *
from opshin.bridge import wraps_uplc


@dataclass
class Point(PlutusData):
    CONSTR_ID = 0
    x: int
    y: int


@wraps_uplc("(lam a (lam b [(builtin multiplyInteger) a b]))")
def mul(a: int, b: int) -> int:
    pass


@wraps_uplc("(program 1.1.0 (lam d [(builtin unIData) [(force (force (builtin sndPair))) [(force (builtin headList)) d]]]))")
def first_value(d: Dict[bytes, int]) -> int:
    pass


@wraps_uplc(code="(lam x [(builtin constrData) (con integer 0) [(force (builtin mkCons)) [(builtin iData) x] [(force (builtin mkCons)) [(builtin iData) x] (con (list data) [])]]])")
def diag(x: int) -> Point:
    pass


@wraps_uplc("(lam xs [(force (builtin mkCons)) (con bytestring #00) xs])")
def prepend_zero(xs: List[bytes]) -> List[bytes]:
    pass


@wraps_uplc("(con bytestring #cafe)")
def magic() -> bytes:
    pass


def validator(x: int, xs: List[bytes], d: Dict[bytes, int]) -> int:
    p = diag(mul(x, 2))
    assert magic() == b"\\xca\\xfe"
    assert mul(3, 4) == 12
    return p.y * 1000 + first_value(d) + len(prepend_zero(xs)) * 100
"""


def write_files(tmpdir: pathlib.Path, files: dict):
    for name, content in files.items():
        path = tmpdir.joinpath(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


def import_python(path: pathlib.Path):
    sys.path.insert(0, str(path.parent))
    try:
        return importlib.import_module(path.stem)
    finally:
        sys.path.pop(0)


@given(
    x=st.integers(),
    xs=st.lists(st.binary(max_size=3), max_size=5),
    k=st.binary(max_size=3),
    v=st.integers(),
)
def test_inline(x, xs, k, v):
    with tempfile.TemporaryDirectory() as tmp:
        name = f"contract_{uuid.uuid4().hex}"
        path = pathlib.Path(tmp).joinpath(f"{name}.py")
        path.write_text(CONTRACT)
        python_result = import_python(path).validator(x, xs, {k: v})
    expected = 2 * x * 1000 + v + (len(xs) + 1) * 100
    assert python_result == expected
    assert eval_uplc_value(CONTRACT, x, xs, {k: v}) == expected


def test_file_relative_to_imported_module():
    """file= is resolved relative to the module that contains the function"""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        lib = f"lib_{uuid.uuid4().hex}"
        write_files(
            tmp,
            {
                f"{lib}/__init__.py": "",
                f"{lib}/impl/sum_list.uplc": SUM_LIST,
                f"{lib}/sums.py": """
from typing import List
from opshin.bridge import wraps_uplc

@wraps_uplc(file="impl/sum_list.uplc")
def sum_list(xs: List[int]) -> int:
    pass
""",
                "contract.py": f"""
from typing import List
from {lib}.sums import *

def validator(xs: List[int]) -> int:
    return sum_list(xs)
""",
            },
        )
        source = tmp.joinpath("contract.py").read_text()
        res = eval_uplc_value(
            source, [1, 2, 3, 4], contract_file=str(tmp.joinpath("contract.py"))
        )
        assert res == 10
        sys.path.insert(0, str(tmp))
        try:
            sums = importlib.import_module(f"{lib}.sums")
        finally:
            sys.path.pop(0)
        assert sums.sum_list([1, 2, 3, 4]) == 10


def test_python_failure():
    @wraps_uplc("(lam x (error))")
    def fail(x: int) -> int:
        pass

    with pytest.raises(Exception):
        fail(1)


def test_python_anything():
    @wraps_uplc("(lam x [(builtin iData) x])")
    def to_data(x: int) -> Anything:
        pass

    assert to_data(5) == RawPlutusData(5)


@pytest.mark.parametrize(
    "decorator,signature,error",
    [
        ('@wraps_uplc("(lam x y)")', "f(x: int) -> int", "free variables"),
        (
            '@wraps_uplc("(lam x x)")',
            "f(x: int) -> Tuple[int, int]",
            "no UPLC representation",
        ),
        ('@wraps_uplc("(lam x x)")', "f(x: int = 1) -> int", "default arguments"),
        ('@wraps_uplc("(lam x")', "f(x: int) -> int", ""),
        ("@wraps_uplc(CODE)", "f(x: int) -> int", "string literals"),
        ('@wraps_uplc("(lam x x)", file="a.uplc")', "f(x: int) -> int", "exactly one"),
    ],
)
def test_invalid(decorator, signature, error):
    source_code = f"""
from typing import Tuple
from opshin.bridge import wraps_uplc

CODE = "(lam x x)"

{decorator}
def {signature}:
    pass

def validator(x: int) -> int:
    y = f(x)
    return x
"""
    with pytest.raises(CompilerError, match=error):
        eval_uplc_value(source_code, 1)


def test_import_required():
    source_code = """
from opshin.prelude import *

@wraps_uplc("(lam x x)")
def f(x: int) -> int:
    pass

def validator(x: int) -> int:
    return f(x)
"""
    with pytest.raises(CompilerError):
        eval_uplc_value(source_code, 1)


def test_runtime_error_propagates():
    source_code = """
from opshin.bridge import wraps_uplc

@wraps_uplc("(lam x (error))")
def f(x: int) -> int:
    pass

def validator(x: int) -> int:
    return f(x)
"""
    assert isinstance(eval_uplc_raw(source_code, 1).result, Exception)


@pytest.mark.parametrize("wrapping", ["raw", "single", "double"])
def test_compiled_hex_file(wrapping):
    """Compiled code (flat, raw or wrapped in CBOR) can be used instead of UPLC text"""
    import cbor2
    from uplc import flatten, parse

    single = flatten(
        parse("(program 1.1.0 (lam a (lam b [(builtin subtractInteger) a b])))")
    )
    encoded = {
        "raw": cbor2.loads(single),
        "single": single,
        "double": cbor2.dumps(single),
    }[wrapping]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        name = f"contract_{uuid.uuid4().hex}"
        write_files(
            tmp,
            {
                "sub.uplc": encoded.hex(),
                f"{name}.py": """
from opshin.bridge import wraps_uplc

@wraps_uplc(file="sub.uplc")
def sub(a: int, b: int) -> int:
    pass

def validator(a: int, b: int) -> int:
    return sub(a, b)
""",
            },
        )
        path = tmp.joinpath(f"{name}.py")
        assert import_python(path).validator(10, 3) == 7
        assert eval_uplc_value(path.read_text(), 10, 3, contract_file=str(path)) == 7
