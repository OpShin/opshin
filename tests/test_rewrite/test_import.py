"""
Tests for imports: every module has its own namespace, as in Python.
Positive cases are executed both in Python and compiled to UPLC.
"""

import ast
import importlib
import pathlib
import sys
import uuid

import pytest

from opshin import builder
from opshin.rewrite.rewrite_import import RewriteImport
from opshin.util import CompilerError
from tests.utils import eval_uplc_value


def make_package(tmp_path: pathlib.Path, files: dict) -> str:
    """Writes the files into a uniquely named package and returns the package name"""
    pkg = f"pkg_{uuid.uuid4().hex}"
    root = tmp_path.joinpath(pkg)
    root.mkdir()
    root.joinpath("__init__.py").write_text("")
    for name, content in files.items():
        path = root.joinpath(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent != root and not path.parent.joinpath("__init__.py").exists():
            path.parent.joinpath("__init__.py").write_text("")
        path.write_text(content.replace("PKG", pkg))
    return pkg


def contract_source(tmp_path, pkg, source: str) -> pathlib.Path:
    path = tmp_path.joinpath(f"contract_{uuid.uuid4().hex}.py")
    path.write_text(source.replace("PKG", pkg))
    return path


def run_python(path: pathlib.Path, *args):
    sys.path.insert(0, str(path.parent))
    try:
        module = importlib.import_module(path.stem)
    finally:
        sys.path.pop(0)
    return module.validator(*args)


def run_both(path: pathlib.Path, *args):
    python_res = run_python(path, *args)
    if isinstance(python_res, str):
        # strings are returned encoded from UPLC
        python_res = python_res.encode()
    uplc_res = eval_uplc_value(path.read_text(), *args, contract_file=str(path))
    assert python_res == uplc_res, (python_res, uplc_res)
    return python_res


def compile_error(path: pathlib.Path, *args) -> str:
    with pytest.raises(CompilerError) as e:
        eval_uplc_value(path.read_text(), *args, contract_file=str(path))
    return str(e.value)


LIB = """
def a(x: int) -> int:
    return x + 1

def b(x: int) -> int:
    return x * 2

def _private(x: int) -> int:
    return x - 1

def uses_private(x: int) -> int:
    return _private(x) + helper(x)

def helper(x: int) -> int:
    return 100
"""


def test_named_import(tmp_path):
    pkg = make_package(tmp_path, {"lib.py": LIB})
    path = contract_source(
        tmp_path,
        pkg,
        """
from PKG.lib import a, b as double

def validator(x: int) -> int:
    return a(x) + double(x)
""",
    )
    assert run_both(path, 3) == 10


def test_named_import_binds_only_named(tmp_path):
    pkg = make_package(tmp_path, {"lib.py": LIB})
    path = contract_source(
        tmp_path,
        pkg,
        """
from PKG.lib import a

def validator(x: int) -> int:
    return b(x)
""",
    )
    with pytest.raises(NameError):
        run_python(path, 1)
    assert "b" in compile_error(path, 1)


def test_import_missing_name(tmp_path):
    pkg = make_package(tmp_path, {"lib.py": LIB})
    path = contract_source(
        tmp_path,
        pkg,
        """
from PKG.lib import does_not_exist

def validator(x: int) -> int:
    return x
""",
    )
    with pytest.raises(ImportError):
        run_python(path, 1)
    assert "cannot import name 'does_not_exist'" in compile_error(path, 1)


def test_module_internal_names_do_not_clash(tmp_path):
    """Definitions with the same name in different modules are independent"""
    pkg = make_package(
        tmp_path,
        {
            "lib.py": LIB,
            "other.py": """
def helper(x: int) -> int:
    return 7

def a(x: int) -> int:
    return helper(x) * 1000
""",
        },
    )
    path = contract_source(
        tmp_path,
        pkg,
        """
from PKG.lib import uses_private, a
from PKG.other import a as other_a

def helper(x: int) -> int:
    return 5

def _private(x: int) -> int:
    return 0

def validator(x: int) -> int:
    return uses_private(x) + a(x) * 10 + other_a(x) + helper(x) + _private(x)
""",
    )
    # uses_private(3) = 2 + 100, a(3) * 10 = 40, other_a(3) = 7000, helper = 5
    assert run_both(path, 3) == 7147


def test_star_import_public_names(tmp_path):
    pkg = make_package(tmp_path, {"lib.py": LIB})
    ok = contract_source(
        tmp_path,
        pkg,
        """
from PKG.lib import *

def validator(x: int) -> int:
    return a(x) + uses_private(x)
""",
    )
    assert run_both(ok, 3) == 106
    private = contract_source(
        tmp_path,
        pkg,
        """
from PKG.lib import *

def validator(x: int) -> int:
    return _private(x)
""",
    )
    with pytest.raises(NameError):
        run_python(private, 1)
    assert "_private" in compile_error(private, 1)


def test_star_import_respects_all(tmp_path):
    pkg = make_package(tmp_path, {"lib.py": '__all__ = ["b"]\n' + LIB})
    ok = contract_source(
        tmp_path,
        pkg,
        """
from PKG.lib import *

def validator(x: int) -> int:
    return b(x)
""",
    )
    assert run_both(ok, 3) == 6
    hidden = contract_source(
        tmp_path,
        pkg,
        """
from PKG.lib import *

def validator(x: int) -> int:
    return a(x)
""",
    )
    with pytest.raises(NameError):
        run_python(hidden, 1)
    compile_error(hidden, 1)


def test_star_import_reexports_imported_names(tmp_path):
    """As in Python, names imported into a module are part of its namespace"""
    pkg = make_package(
        tmp_path,
        {"lib.py": LIB, "reexport.py": "from PKG.lib import a\n\nC = 4\n"},
    )
    path = contract_source(
        tmp_path,
        pkg,
        """
from PKG.reexport import *

def validator(x: int) -> int:
    return a(x) + C
""",
    )
    assert run_both(path, 1) == 6


def test_no_transitive_leak(tmp_path):
    """A module can not use names of other modules it did not import"""
    pkg = make_package(
        tmp_path,
        {
            "lib.py": LIB,
            "user.py": """
def f(x: int) -> int:
    return a(x)
""",
        },
    )
    path = contract_source(
        tmp_path,
        pkg,
        """
from PKG.lib import a
from PKG.user import f

def validator(x: int) -> int:
    return f(x)
""",
    )
    with pytest.raises(NameError):
        run_python(path, 1)
    compile_error(path, 1)


def test_unknown_name_does_not_resolve_to_main_definition(tmp_path):
    pkg = make_package(
        tmp_path,
        {"user.py": "def f(x: int) -> int:\n    return g(x)\n"},
    )
    path = contract_source(
        tmp_path,
        pkg,
        """
from PKG.user import f

def g(x: int) -> int:
    return x

def validator(x: int) -> int:
    return f(x)
""",
    )
    compile_error(path, 1)


def test_import_module(tmp_path):
    pkg = make_package(
        tmp_path,
        {"lib.py": LIB, "sub/deep.py": "def h(x: int) -> int:\n    return x * 3\n"},
    )
    path = contract_source(
        tmp_path,
        pkg,
        """
import PKG.lib
import PKG.sub.deep
import PKG.lib as l
from PKG.sub import deep

def validator(x: int) -> int:
    return PKG.lib.a(x) + l.b(x) + PKG.sub.deep.h(x) + deep.h(1)
""",
    )
    assert run_both(path, 2) == 3 + 4 + 6 + 3


@pytest.mark.parametrize(
    "body,error",
    [
        ("    m = l\n    return x", "attributes"),
        ("    return l.missing(x)", "has no attribute 'missing'"),
    ],
)
def test_import_module_invalid(tmp_path, body, error):
    pkg = make_package(tmp_path, {"lib.py": LIB})
    path = contract_source(
        tmp_path,
        pkg,
        f"""
import PKG.lib as l

def validator(x: int) -> int:
{body}
""",
    )
    assert error in compile_error(path, 1)


def test_local_names_shadow_imports(tmp_path):
    pkg = make_package(tmp_path, {"lib.py": LIB})
    path = contract_source(
        tmp_path,
        pkg,
        """
from typing import List
from PKG.lib import a, b

def validator(x: int) -> int:
    a = x * 10
    ys: List[int] = [b for b in [1, 2]]
    return a + ys[1] + b(x)
""",
    )
    assert run_both(path, 1) == 10 + 2 + 2


def test_module_compiled_once(tmp_path):
    pkg = make_package(
        tmp_path,
        {"lib.py": LIB, "mid.py": "from PKG.lib import a\n\nX = 1\n"},
    )
    path = contract_source(
        tmp_path,
        pkg,
        """
from PKG.lib import a
from PKG.mid import X
from PKG.lib import b

def validator(x: int) -> int:
    return a(x) + b(X)
""",
    )
    linked = RewriteImport(filename=str(path)).visit(ast.parse(path.read_text()))
    names = [s.name for s in linked.body if isinstance(s, ast.FunctionDef)]
    assert len([n for n in names if n.startswith("a·")]) == 1
    assert run_both(path, 1) == 4


def test_special_names_must_be_imported_per_module(tmp_path):
    pkg = make_package(
        tmp_path,
        {"lib.py": "def f(xs: List[int]) -> int:\n    return len(xs)\n"},
    )
    path = contract_source(
        tmp_path,
        pkg,
        """
from typing import List
from PKG.lib import f

def validator(x: int) -> int:
    return f([x])
""",
    )
    # (Python 3.14 evaluates annotations lazily, in OpShin they are required)
    assert "from typing import List" in compile_error(path, 1)


def test_library_validator_is_not_the_validator(tmp_path):
    pkg = make_package(
        tmp_path, {"lib.py": "def validator(x: int) -> int:\n    return 0\n"}
    )
    path = contract_source(
        tmp_path,
        pkg,
        """
def validator(x: int) -> int:
    return x + 1

from PKG.lib import validator as lib_validator
""",
    )
    assert run_both(path, 1) == 2


def test_imported_dataclasses(tmp_path):
    """Imported records keep their names (str) and support forward references"""
    pkg = make_package(
        tmp_path,
        {
            "types.py": """
from typing import List, Union
from dataclasses import dataclass
from pycardano import Datum as Anything, PlutusData

@dataclass
class Leaf(PlutusData):
    CONSTR_ID = 0
    value: int

@dataclass
class Node(PlutusData):
    CONSTR_ID = 1
    children: List[Leaf]

def leaf_value(t: "Leaf") -> int:
    return t.value

def total(t: Union[Node, Leaf]) -> int:
    if isinstance(t, Leaf):
        return leaf_value(t)
    return sum([leaf_value(c) for c in t.children])
""",
        },
    )
    path = contract_source(
        tmp_path,
        pkg,
        """
from PKG.types import Leaf, Node, total

def validator(x: int) -> str:
    tree = Node([Leaf(x), Leaf(2), Leaf(3)])
    return str(total(tree)) + str(Leaf(x))
""",
    )
    assert run_both(path, 1) == b"6Leaf(value=1)"


def test_cyclic_import(tmp_path):
    pkg = make_package(
        tmp_path,
        {
            "even.py": """
def is_even(n: int) -> bool:
    return True if n == 0 else is_odd(n - 1)

from PKG.odd import is_odd
""",
            "odd.py": """
from PKG.even import is_even

def is_odd(n: int) -> bool:
    return False if n == 0 else is_even(n - 1)
""",
        },
    )
    path = contract_source(
        tmp_path,
        pkg,
        """
from PKG.even import is_even

def validator(x: int) -> bool:
    return is_even(x)
""",
    )
    assert run_both(path, 4) == 1


def test_relative_import(tmp_path):
    pkg = make_package(
        tmp_path,
        {
            "lib.py": LIB,
            "rel.py": "from .lib import a\n\ndef f(x: int) -> int:\n    return a(x) * 2\n",
        },
    )
    path = contract_source(
        tmp_path,
        pkg,
        """
from PKG.rel import f

def validator(x: int) -> int:
    return f(x)
""",
    )
    assert run_both(path, 1) == 4


def test_nested_import_of_regular_module(tmp_path):
    pkg = make_package(tmp_path, {"lib.py": LIB})
    path = contract_source(
        tmp_path,
        pkg,
        """
def validator(x: int) -> int:
    from PKG.lib import a
    return a(x)
""",
    )
    assert "top level" in compile_error(path, 1)


def test_reserved_name_character():
    source_code = """
def validator(x: int) -> int:
    a·b = x
    return a·b
"""
    with pytest.raises(CompilerError, match="reserved"):
        builder._compile(source_code)


def test_import_prelude_module():
    import opshin.prelude

    source_code = """
import opshin.prelude

def validator(x: int) -> int:
    return opshin.prelude.Nothing().CONSTR_ID + x
"""
    assert eval_uplc_value(source_code, 1) == opshin.prelude.Nothing.CONSTR_ID + 1


def test_import_special_module_without_from():
    source_code = """
import typing

def validator(a: int) -> int:
    return a
"""
    with pytest.raises(CompilerError, match="from typing import"):
        builder._compile(source_code)


def test_import_invalid_module():
    source_code = """
from non_existent_module import *
def validator(a: int) -> int:
    return a + 1
    """
    with pytest.raises(CompilerError) as e:
        builder._compile(source_code)
    assert "non_existent_module" in str(e).lower(), "Unexpected error message"
    assert "no module named" in str(e).lower(), "Unexpected error message"
