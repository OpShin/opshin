import typing
from _ast import ImportFrom, AST, Store, Assign, Name
from dataclasses import dataclass

import pluthon as plt

from ..typed_ast import *
from ..type_impls import (
    ArrayType,
    BuiltinValueInstanceType,
    BuiltinValueType,
    ClassType,
    FunctionType,
    InstanceType,
    ListType,
    PolymorphicFunction,
    PolymorphicFunctionType,
    Type,
    ValueDictInstanceType,
    array_to_list,
)
from ..util import CompilingNodeTransformer, OLambda, OVar, force_params

"""
Resolves imports of the opt-in builtin types: opshin.std.array and opshin.std.value
"""

ARRAY_MODULE = "opshin.std.array"
VALUE_MODULE = "opshin.std.value"


@dataclass(frozen=True, unsafe_hash=True)
class ArrayGenericType(ClassType):
    """The generic class Array, which needs to be parameterized as in Array[int]"""

    def __ge__(self, other):
        return isinstance(other, ArrayGenericType)

    def python_type(self):
        return "Array"


class ToArrayImpl(PolymorphicFunction):
    def type_from_args(self, args: typing.List[Type]) -> FunctionType:
        assert (
            len(args) == 1
        ), f"'to_array' takes only one argument, but {len(args)} were given"
        typ = args[0]
        assert isinstance(typ, InstanceType) and isinstance(
            typ.typ, ListType
        ), f"'to_array' expects a list, found {typ.python_type()}"
        return FunctionType(args, InstanceType(ArrayType(typ.typ.typ)))

    def impl_from_args(self, args: typing.List[Type]) -> plt.AST:
        return OLambda(["x"], plt.ListToArray(OVar("x")))


class ToListImpl(PolymorphicFunction):
    def type_from_args(self, args: typing.List[Type]) -> FunctionType:
        assert (
            len(args) == 1
        ), f"'to_list' takes only one argument, but {len(args)} were given"
        typ = args[0]
        assert isinstance(typ, InstanceType) and isinstance(
            typ.typ, ArrayType
        ), f"'to_list' expects an array, found {typ.python_type()}"
        return FunctionType(args, InstanceType(ListType(typ.typ.typ)))

    def impl_from_args(self, args: typing.List[Type]) -> plt.AST:
        return OLambda(["x"], array_to_list(OVar("x"), args[0].typ.typ))


ToBuiltinValueType = InstanceType(
    FunctionType([ValueDictInstanceType], BuiltinValueInstanceType)
)


def _array_import(name: str):
    if name == "Array":
        return ArrayGenericType(), plt.Unit()
    if name == "to_array":
        return InstanceType(PolymorphicFunctionType(ToArrayImpl())), plt.Unit()
    if name == "to_list":
        return InstanceType(PolymorphicFunctionType(ToListImpl())), plt.Unit()
    raise AssertionError(f"Unsupported import from {ARRAY_MODULE} '{name}'")


def _value_import(name: str):
    if name == "BuiltinValue":
        return BuiltinValueType(), plt.Unit()
    if name == "to_builtin_value":
        return ToBuiltinValueType, force_params(
            plt.Lambda(["v"], plt.UnValueData(plt.MapData(plt.Var("v"))))
        )
    raise AssertionError(f"Unsupported import from {VALUE_MODULE} '{name}'")


class RewriteImportBuiltinTypes(CompilingNodeTransformer):
    step = "Resolving imports and usage of std.array and std.value"

    def visit_ImportFrom(self, node: ImportFrom) -> typing.Union[typing.List[AST], AST]:
        if node.module not in (ARRAY_MODULE, VALUE_MODULE):
            return node
        additional_assigns = []
        for n in node.names:
            if node.module == ARRAY_MODULE:
                # Array is a generic and resolved by name in annotations
                assert (
                    n.name != "Array" or n.asname is None
                ), "Renaming Array is not supported"
                typ, impl = _array_import(n.name)
            else:
                typ, impl = _value_import(n.name)
            imported_name = n.name if n.asname is None else n.asname
            if isinstance(typ, ClassType):
                additional_assigns.append(
                    Assign(
                        targets=[Name(id=imported_name, ctx=Store())],
                        value=RawPlutoExpr(expr=impl, typ=typ),
                    )
                )
            else:
                additional_assigns.append(
                    TypedAssign(
                        targets=[TypedName(id=imported_name, typ=typ, ctx=Store())],
                        value=RawPlutoExpr(typ=typ, expr=impl),
                    )
                )
        return additional_assigns
