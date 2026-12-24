import re
from _ast import ImportFrom, AST, Name, Call, Constant
from copy import copy, deepcopy
from dataclasses import dataclass
from typing import Optional

import pluthon as plt
import uplc.ast
from ..bridge import to_uplc_fun_name, load_uplc_term, WRAPS_UPLC_NAME
from ..type_impls import (
    display_name,
    AnyType,
    AtomicType,
    DictType,
    InstanceType,
    ListType,
    RecordType,
    TupleType,
    UnionType,
)
from .rewrite_import_bls12_381 import BLS12_381_ENTRIES

from ..util import CompilingNodeTransformer
from ..typed_ast import *

"""
Checks that there was an import of wraps_builtin if there are any wrapped builtins
"""

DECORATOR_NAME = "wraps_builtin"


@dataclass
class RawUPLC(plt.AST):
    """A closed UPLC term embedded into pluthon"""

    term: uplc.ast.AST

    def compile(self):
        return deepcopy(self.term)

    def dumps(self) -> str:
        return f"(uplc {self.term.dumps()})"


def check_uplc_abi_type(typ, function_name: str):
    """Checks that the type has a representation in the ABI of raw UPLC functions"""
    assert isinstance(typ, InstanceType)
    t = typ.typ
    if isinstance(t, ListType):
        return check_uplc_abi_type(t.typ, function_name)
    ok = (
        (isinstance(t, AtomicType) and not isinstance(t, TupleType))
        or isinstance(t, (DictType, RecordType, UnionType, AnyType))
        or any(isinstance(t, type(b)) for b in BLS12_381_ENTRIES.values())
    )
    assert (
        ok
    ), f"Type {typ.python_type()} in the signature of @wraps_uplc function {function_name} has no UPLC representation"


class RewriteImportUPLCBuiltins(CompilingNodeTransformer):
    step = "Resolving imports and usage of UPLC builtins"

    imports_uplc_builtins = False

    def __init__(self):
        self.imported_names = set()

    def visit_ImportFrom(self, node: ImportFrom) -> Optional[AST]:
        if node.module != "opshin.bridge":
            return node
        for n in node.names:
            assert n.name in (
                DECORATOR_NAME,
                WRAPS_UPLC_NAME,
            ), "Imports something other from the bridge than wraps_builtin and wraps_uplc"
            assert n.asname is None, f"Renames {n.name}. This is forbidden."
            self.imported_names.add(n.name)
        self.imports_uplc_builtins = True
        return None

    def visit_FunctionDef(self, node: TypedFunctionDef) -> AST:
        if not node.decorator_list or len(node.decorator_list) != 1:
            return node
        decorator = node.decorator_list[0]
        if isinstance(decorator, Call):
            return self.visit_raw_uplc_function(node, decorator)
        is_wrapped = any(isinstance(n, Name) and n.id for n in node.decorator_list)
        if not is_wrapped:
            return node
        assert (
            self.imports_uplc_builtins
        ), "To wrap builtin functions, you need to import the builtin function. Add `from opshin.bridge import wraps_builtin` to your code."
        # we replace the body with a forwarded call to the wrapped builtin
        CamelCaseFunName = to_uplc_fun_name(display_name(node.orig_name))
        if CamelCaseFunName.startswith("Verify") and CamelCaseFunName.endswith(
            "_Signature"
        ):
            CamelCaseFunName = CamelCaseFunName.removesuffix("_Signature") + "Signature"
        uplc_fun = plt.__dict__[CamelCaseFunName]
        pluto_expression = RawPlutoExpr(
            typ=node.typ.typ.rettyp,
            expr=uplc_fun(
                *(plt.Force(plt.Var(a.arg)) for a in node.args.args),
            ),
        )
        node_cp = copy(node)
        node_cp.body = [TypedReturn(pluto_expression, typ=node.typ.typ.rettyp)]
        return node_cp

    def visit_raw_uplc_function(self, node: TypedFunctionDef, decorator: Call) -> AST:
        assert (
            WRAPS_UPLC_NAME in self.imported_names
        ), "To implement functions in UPLC, add `from opshin.bridge import wraps_uplc` to your code."
        assert all(
            isinstance(a, Constant) and isinstance(a.value, str) for a in decorator.args
        ) and all(
            k.arg in ("code", "file")
            and isinstance(k.value, Constant)
            and isinstance(k.value.value, str)
            for k in decorator.keywords
        ), "@wraps_uplc takes the UPLC code or file as string literals"
        assert (
            len(decorator.args) <= 1
        ), "@wraps_uplc takes at most one positional argument"
        kwargs = {k.arg: k.value.value for k in decorator.keywords}
        code = decorator.args[0].value if decorator.args else kwargs.get("code")
        term = load_uplc_term(code, kwargs.get("file"))
        functyp = node.typ.typ
        assert (
            not functyp.default_count
        ), "@wraps_uplc functions can not have default arguments"
        for t in [*functyp.argtyps, functyp.rettyp]:
            check_uplc_abi_type(t, node.orig_name)
        pluto_expression = RawPlutoExpr(
            typ=functyp.rettyp,
            expr=plt.Apply(
                RawUPLC(term), *(plt.Force(plt.Var(a.arg)) for a in node.args.args)
            ),
        )
        node_cp = copy(node)
        node_cp.body = [TypedReturn(pluto_expression, typ=functyp.rettyp)]
        return node_cp
