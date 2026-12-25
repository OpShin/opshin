"""Bridging tools between uplc and opshin"""

import inspect
import pathlib
import typing
from functools import wraps

import re

import uplc.ast
import uplc.lexer
import uplc.tools
import cbor2
import uplc.util
import pycardano
from pycardano import PlutusData, RawCBOR

from opshin.std.bls12_381 import (
    BLS12381G1Element,
    BLS12381G2Element,
    BLS12381MillerLoopResult,
)
from opshin.std.array import Array
from opshin.std.value import BuiltinValue


def to_uplc_builtin(a):
    if isinstance(a, bool):
        return uplc.ast.BuiltinBool(a)
    if isinstance(a, int):
        return uplc.ast.BuiltinInteger(a)
    if isinstance(a, str):
        return uplc.ast.BuiltinString(a)
    if isinstance(a, bytes):
        return uplc.ast.BuiltinByteString(a)
    if isinstance(a, list):
        return uplc.ast.BuiltinList(list(map(to_uplc_builtin, a)))
    if isinstance(a, PlutusData):
        return uplc.ast.data_from_cbor(a.to_cbor())
    if isinstance(a, BLS12381G1Element):
        return uplc.ast.BuiltinBLS12381G1Element(a._value)
    if isinstance(a, BLS12381G2Element):
        return uplc.ast.BuiltinBLS12381G2Element(a._value)
    if isinstance(a, BLS12381MillerLoopResult):
        return uplc.ast.BuiltinBLS12381Mlresult(a._value)
    if isinstance(a, BuiltinValue):
        return a._value
    if isinstance(a, Array):
        return uplc.ast.BuiltinArray(list(map(to_uplc_builtin, a._values)))
    raise NotImplementedError(f"Cannot convert {a} to uplc builtin")


def to_python(a):
    if (
        isinstance(a, uplc.ast.BuiltinInteger)
        or isinstance(a, uplc.ast.BuiltinString)
        or isinstance(a, uplc.ast.BuiltinByteString)
        or isinstance(a, uplc.ast.BuiltinBool)
    ):
        return a.value
    if isinstance(a, uplc.ast.BuiltinUnit):
        return None
    # TODO how to remap dict? use type annotations?
    if isinstance(a, uplc.ast.BuiltinList):
        return list(map(to_python, a.values))
    # TODO how to remap data? use type annotations?
    if isinstance(a, uplc.ast.PlutusData):
        return RawCBOR(uplc.ast.plutus_cbor_dumps(a))
    if isinstance(a, uplc.ast.BuiltinBLS12381G1Element):
        return BLS12381G1Element(a.value)
    if isinstance(a, uplc.ast.BuiltinBLS12381G2Element):
        return BLS12381G2Element(a.value)
    if isinstance(a, uplc.ast.BuiltinBLS12381Mlresult):
        return BLS12381MillerLoopResult(a.value)
    if isinstance(a, uplc.ast.BuiltinValue):
        return BuiltinValue(a)
    if isinstance(a, uplc.ast.BuiltinArray):
        return Array(list(map(to_python, a.values)))
    raise NotImplementedError(f"Cannot convert {a} to python")


def to_uplc_fun_name(snake_case_fun_name: str) -> str:
    fun_parts = []
    orig_name = snake_case_fun_name
    for match in re.finditer("[^_]+", orig_name):
        # keep underscore if starts/ends with decimal
        sub_part = match.group(0)
        if re.match(r"\d", sub_part[0]) and fun_parts and fun_parts[-1] != "_":
            fun_parts.append("_")
        fun_parts.append(sub_part.capitalize())
        if re.match(r"\d", sub_part[-1]):
            fun_parts.append("_")
    if fun_parts and fun_parts[-1] == "_":
        fun_parts.pop(-1)

    CamelCaseFunName = "".join(fun_parts)
    if CamelCaseFunName.startswith("Verify") and CamelCaseFunName.endswith(
        "_Signature"
    ):
        CamelCaseFunName = CamelCaseFunName.removesuffix("_Signature") + "Signature"
    return CamelCaseFunName


def wraps_builtin(func):
    snake_case_fun_name = func.__name__
    CamelCaseFunName = to_uplc_fun_name(snake_case_fun_name)

    @wraps(func)
    def wrapped(*args):
        """
        A UPLC builtin that was wrapped to be available in OpShin/Python.
        The type annotation of the original function is preserved.
        """
        uplc_fun = uplc.ast.BuiltInFun.__dict__[CamelCaseFunName]
        return to_python(
            uplc.ast.BuiltInFunEvalMap[uplc_fun](*(map(to_uplc_builtin, args)))
        )

    return wrapped


WRAPS_UPLC_NAME = "wraps_uplc"


def _single_cbor_wrapped(b: bytes) -> bytes:
    """Normalizes a flat encoded program to a single layer of CBOR wrapping"""

    def cbor_bytes(x: bytes):
        try:
            res = cbor2.loads(x)
        except Exception:
            return None
        return res if isinstance(res, bytes) else None

    inner = cbor_bytes(b)
    if inner is None:
        # not wrapped at all
        return cbor2.dumps(b)
    if cbor_bytes(inner) is not None:
        # doubly wrapped (e.g. cardano-cli script files)
        return inner
    return b


def load_uplc_term(code: typing.Optional[str], file: typing.Optional[str]):
    """Parses the UPLC term of a raw UPLC function, given as source code or as path to a .uplc file"""
    assert (code is None) != (
        file is None
    ), "Specify exactly one of the UPLC code or the file containing it"
    if file is not None:
        code = pathlib.Path(file).read_text()
    code = uplc.lexer.strip_comments(code).strip()
    if re.fullmatch(r"([0-9a-fA-F]{2})+", code):
        # compiled code: flat encoding, raw or wrapped in one or two layers of CBOR
        term = uplc.tools.unflatten(_single_cbor_wrapped(bytes.fromhex(code))).term
    else:
        if not code.startswith("(program"):
            code = f"(program 1.1.0 {code})"
        term = uplc.parse(code).term
    unbound = uplc.util.UnboundVariableVisitor()
    unbound.visit(term)
    assert (
        not unbound.unbound
    ), f"The UPLC term must be closed, but refers to free variables {sorted(unbound.unbound)}"
    return term


def _to_uplc_typed(value, annotation):
    """Converts a Python value to the UPLC constant of the internal representation of annotation"""
    origin = typing.get_origin(annotation)
    if annotation is bool:
        return uplc.ast.BuiltinBool(value)
    if annotation is int:
        return uplc.ast.BuiltinInteger(value)
    if annotation is bytes:
        return uplc.ast.BuiltinByteString(value)
    if annotation is str:
        return uplc.ast.BuiltinString(value)
    if annotation is None or annotation is type(None):
        return uplc.ast.BuiltinUnit()
    if annotation in (BLS12381G1Element, BLS12381G2Element, BLS12381MillerLoopResult):
        return to_uplc_builtin(value)
    if origin is list:
        (elem,) = typing.get_args(annotation)
        return uplc.ast.BuiltinList(
            [_to_uplc_typed(v, elem) for v in value], _uplc_sample(elem)
        )
    if origin is dict:
        return uplc.ast.BuiltinList(
            [uplc.ast.BuiltinPair(_to_data(k), _to_data(v)) for k, v in value.items()],
            _uplc_sample(annotation, in_list=True),
        )
    # everything else is represented as data
    return _to_data(value)


def _to_data(value):
    from .util import datum_to_cbor

    return uplc.ast.data_from_cbor(datum_to_cbor(value))


def _uplc_sample(annotation, in_list=False):
    """A sample value of the representation of annotation (determines the type of empty lists)"""
    if typing.get_origin(annotation) is dict and in_list:
        return uplc.ast.BuiltinPair(
            uplc.ast.PlutusInteger(0), uplc.ast.PlutusInteger(0)
        )
    if typing.get_origin(annotation) is dict:
        return uplc.ast.BuiltinList([], _uplc_sample(annotation, in_list=True))
    if typing.get_origin(annotation) is list:
        return uplc.ast.BuiltinList([], _uplc_sample(typing.get_args(annotation)[0]))
    if annotation in (bool, int, bytes, str, None, type(None)):
        return _to_uplc_typed(
            {bool: False, int: 0, bytes: b"", str: ""}.get(annotation), annotation
        )
    if annotation is BLS12381G1Element:
        return uplc.ast.BuiltinBLS12381G1Element(uplc.ast.BlstP1Element())
    if annotation is BLS12381G2Element:
        return uplc.ast.BuiltinBLS12381G2Element(uplc.ast.BlstP2Element())
    if annotation is BLS12381MillerLoopResult:
        return uplc.ast.BuiltinBLS12381Mlresult(uplc.ast.BlstFP12Element())
    return uplc.ast.PlutusInteger(0)


def _from_uplc_typed(value, annotation):
    """Converts a UPLC constant of the internal representation of annotation to Python"""
    origin = typing.get_origin(annotation)
    if annotation in (bool, int, bytes, str):
        assert isinstance(value, uplc.ast.Constant) and not isinstance(
            value, uplc.ast.PlutusData
        ), f"Expected a {annotation.__name__}, got {value}"
        return value.value
    if annotation is None or annotation is type(None):
        assert isinstance(value, uplc.ast.BuiltinUnit), f"Expected unit, got {value}"
        return None
    if annotation in (BLS12381G1Element, BLS12381G2Element, BLS12381MillerLoopResult):
        return to_python(value)
    if origin is list:
        (elem,) = typing.get_args(annotation)
        return [_from_uplc_typed(v, elem) for v in value.values]
    if origin is dict:
        key, val = typing.get_args(annotation)
        return {
            _from_data(p.l_value, key): _from_data(p.r_value, val) for p in value.values
        }
    return _from_data(value, annotation)


def _from_data(value, annotation):
    from .__main__ import plutus_data_from_cbor

    assert isinstance(value, uplc.ast.PlutusData), f"Expected data, got {value}"
    cbor = uplc.ast.plutus_cbor_dumps(value)
    if annotation == pycardano.Datum:
        # Anything: untyped data
        return pycardano.RawPlutusData.from_cbor(cbor)
    res = plutus_data_from_cbor(annotation, cbor)
    assert res is not None, f"Can not convert data to {annotation}"
    return res


def wraps_uplc(code: typing.Optional[str] = None, *, file: typing.Optional[str] = None):
    """
    Implements the decorated function in raw UPLC, given as source code or as path to a .uplc file
    (relative paths are resolved relative to the file containing the function).
    The body of the decorated function is ignored, its type annotations define the interface.

    ```python
    from opshin.bridge import wraps_uplc

    @wraps_uplc("(lam a (lam b [(builtin multiplyInteger) a b]))")
    def mul(a: int, b: int) -> int:
        pass

    @wraps_uplc(file="lib/sum_list.uplc")
    def sum_list(xs: List[int]) -> int:
        pass
    ```

    The UPLC term is a function that takes the arguments one by one (curried) and returns the result.
    Arguments and result use OpShin's internal representation of the annotated types:

    | annotation | UPLC type |
    |---|---|
    | `int`, `bytes`, `str`, `bool`, `None` | `integer`, `bytestring`, `string`, `bool`, `unit` |
    | `List[T]` | `(list <representation of T>)` |
    | `Dict[K, V]` | `(list (pair data data))`, keys and values as data |
    | PlutusData classes, `Union[...]`, `Anything` | `data` |
    | `BLS12381G1Element`, `BLS12381G2Element`, `BLS12381MillerLoopResult` | `bls12_381_G1_element`, `bls12_381_G2_element`, `bls12_381_mlresult` |

    Tuples and functions can not be passed. A function without arguments is the term itself
    (evaluated on every call). The term must be closed, i.e. not refer to variables outside of it.
    It may be given as a bare term, as a program `(program 1.1.0 ...)`, or as compiled code in hex
    (flat encoding, raw or wrapped in one or two layers of CBOR, as exported by other compilers).
    When the contract is executed in Python, the term is evaluated with the uplc package.
    """

    def decorator(func):
        path = file
        if path is not None and not pathlib.Path(path).is_absolute():
            path = str(
                pathlib.Path(inspect.getfile(func)).parent.absolute().joinpath(path)
            )
        term = load_uplc_term(code, path)
        signature = inspect.signature(func)
        hints = typing.get_type_hints(func)

        @wraps(func)
        def wrapped(*args):
            applied = term
            for a, p in zip(args, signature.parameters):
                applied = uplc.ast.Apply(applied, _to_uplc_typed(a, hints[p]))
            res = uplc.eval(uplc.ast.Program((1, 1, 0), applied))
            if isinstance(res.result, Exception):
                raise res.result
            return _from_uplc_typed(res.result, hints["return"])

        return wrapped

    return decorator
