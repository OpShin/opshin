import ast

import importlib.machinery
import importlib.util
import pathlib
import typing
import sys
from ast import *
from copy import copy
from dataclasses import dataclass, field

from ..util import CompilingNodeTransformer

"""
Resolves imports by linking all imported modules into a single module.

Every module has its own namespace, as in Python:
- the top-level definitions of imported modules are renamed to unique names `<name>·<module>`
  (valid Python identifiers, the middle dot is not allowed in user-defined names),
  the definitions of the main module keep their names
- `from m import a, b as c` binds only the named definitions, `from m import *` binds the public names
  of m (respecting `__all__`), `import m` / `import m as n` binds a module whose attributes are
  resolved at compile time (`m.f`, `pkg.sub.f`)
- names are resolved with Python's scoping rules (function locals, comprehensions, class bodies)
- each module is compiled once, after the modules it depends on

Imports from the special modules (typing, pycardano, ...) are kept as they are and bind their names
in the importing module only: every module has to import the special names it uses.
"""


def find_module_spec(name, package=None, search_paths=None):
    """Find a Python module without importing or executing it."""
    absolute_name = importlib.util.resolve_name(name, package)
    parts = absolute_name.split(".")
    path = search_paths
    spec = None
    for i in range(len(parts)):
        qualified_name = ".".join(parts[: i + 1])
        spec = importlib.machinery.PathFinder.find_spec(qualified_name, path)
        if spec is None:
            raise ModuleNotFoundError(
                f"No module named {absolute_name!r}", name=absolute_name
            )
        if i != len(parts) - 1:
            path = spec.submodule_search_locations
            if path is None:
                raise ModuleNotFoundError(
                    f"No module named {absolute_name!r}; {qualified_name!r} is not a package",
                    name=absolute_name,
                )
    return spec


class RewriteLocation(CompilingNodeTransformer):
    def __init__(self, orig_node):
        self.orig_node = orig_node

    def visit(self, node):
        node = ast.copy_location(node, self.orig_node)
        return super().visit(node)


SPECIAL_IMPORTS = [
    "pycardano",
    "typing",
    "dataclasses",
    "hashlib",
    "opshin.bridge",
    "opshin.std.integrity",
    "opshin.std.bls12_381",
    "opshin.std.array",
    "opshin.std.value",
]

# names that are only available when imported from the special module
SPECIAL_NAMES = {
    **{n: "typing" for n in ("Dict", "List", "Tuple", "Union", "Self")},
    "PlutusData": "pycardano",
    "Anything": "pycardano",
    "Datum": "pycardano",
    "dataclass": "dataclasses",
    "astuple": "dataclasses",
    **{n: "hashlib" for n in ("sha256", "sha3_256", "blake2b")},
    "wraps_builtin": "opshin.bridge",
    "wraps_uplc": "opshin.bridge",
    "check_integrity": "opshin.std.integrity",
    **{
        n: "opshin.std.bls12_381"
        for n in (
            "BLS12381G1Element",
            "BLS12381G2Element",
            "BLS12381MillerLoopResult",
        )
    },
}


def import_hint(name: str) -> str:
    if name in ("Anything", "PlutusData", "Datum"):
        return "from pycardano import Datum as Anything, PlutusData"
    return f"from {SPECIAL_NAMES[name]} import {name}"


def implicit_names() -> typing.Set[str]:
    """Names that are available without import (builtins)"""
    from ..fun_impls import PythonBuiltIn
    from ..type_inference import INITIAL_SCOPE

    return ({b.name for b in PythonBuiltIn} | set(INITIAL_SCOPE)) - set(SPECIAL_NAMES)


MANGLE_SEPARATOR = "·"


def mangle(name: str, module_name: str) -> str:
    return name + MANGLE_SEPARATOR + module_name.replace(".", MANGLE_SEPARATOR)


@dataclass
class ModuleRef:
    """A module (or package) bound to a name by `import`"""

    name: str
    module: typing.Optional["LinkedModule"] = None
    children: typing.Dict[str, "ModuleRef"] = field(default_factory=dict)

    def attribute(self, attr: str):
        if attr in self.children:
            return self.children[attr]
        if self.module is not None and attr in self.module.ns:
            return self.module.ns[attr]
        raise AttributeError(f"module {self.name!r} has no attribute {attr!r}")


@dataclass
class LinkedModule:
    name: str
    is_main: bool
    # local name -> global name (str) or ModuleRef
    ns: typing.Dict[str, typing.Union[str, ModuleRef]] = field(default_factory=dict)
    # local name -> global name of the definitions in the module itself
    own: typing.Dict[str, str] = field(default_factory=dict)
    all: typing.Optional[typing.List[str]] = None
    linking: bool = True

    def exports(self) -> typing.Dict[str, typing.Union[str, ModuleRef]]:
        if self.all is not None:
            missing = [n for n in self.all if n not in self.ns]
            assert (
                not missing
            ), f"__all__ of module {self.name} contains undefined names {missing}"
            return {n: self.ns[n] for n in self.all}
        return {n: v for n, v in self.ns.items() if not n.startswith("_")}


class BindingCollector(NodeVisitor):
    """Collects the names bound in a scope (not descending into nested scopes)"""

    def __init__(self, include_imports: bool = False):
        # imports inside functions (only from special modules) bind local names
        self.include_imports = include_imports
        self.names = []

    def add(self, name: str):
        if name not in self.names:
            self.names.append(name)

    def visit_Name(self, node: Name):
        if isinstance(node.ctx, Store):
            self.add(node.id)

    def visit_FunctionDef(self, node: FunctionDef):
        self.add(node.name)

    def visit_ClassDef(self, node: ClassDef):
        self.add(node.name)

    def visit_Lambda(self, node: Lambda):
        pass

    def visit_comprehension_scope(self, node):
        # generator targets are local to the comprehension, assignment expressions bind outside
        for n in ast.walk(node):
            if isinstance(n, NamedExpr) and isinstance(n.target, Name):
                self.add(n.target.id)

    visit_ListComp = visit_comprehension_scope
    visit_SetComp = visit_comprehension_scope
    visit_DictComp = visit_comprehension_scope
    visit_GeneratorExp = visit_comprehension_scope

    def visit_ExceptHandler(self, node: ExceptHandler):
        if node.name is not None:
            self.add(node.name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ImportFrom):
        if self.include_imports:
            for n in node.names:
                self.add(n.asname or n.name)

    def visit_Import(self, node: Import):
        pass


def bound_names(
    statements: typing.List[stmt],
    args: typing.List[str] = (),
    include_imports: bool = False,
):
    collector = BindingCollector(include_imports)
    for a in args:
        collector.add(a)
    for s in statements:
        collector.visit(s)
    return collector.names


def function_arg_names(node: FunctionDef) -> typing.List[str]:
    a = node.args
    names = [x.arg for x in a.posonlyargs + a.args + a.kwonlyargs]
    if a.vararg is not None:
        names.append(a.vararg.arg)
    if a.kwarg is not None:
        names.append(a.kwarg.arg)
    return names


class NameResolver(NodeTransformer):
    """Rewrites the names of a module to the global names of their definitions"""

    def __init__(self, module: LinkedModule, implicit: typing.Set[str]):
        self.module = module
        self.implicit = implicit
        self.scopes: typing.List[typing.Set[str]] = []
        self.in_annotation = False

    def resolve(self, name: str, ctx) -> typing.Union[str, ModuleRef]:
        for scope in reversed(self.scopes):
            if name in scope:
                return name
        if isinstance(ctx, Store):
            # top-level assignment to a definition of this module
            return self.module.own[name]
        if name in self.module.ns:
            return self.module.ns[name]
        if name in self.implicit:
            return name
        if name in SPECIAL_NAMES:
            raise NameError(
                f"{name} must be imported in every module that uses it, but is not imported "
                f"in module {self.module.name}. Please add '{import_hint(name)}'"
            )
        # unknown names are reported later, they must not resolve to definitions of other modules
        return name if self.module.is_main else mangle(name, self.module.name)

    def visit_Name(self, node: Name) -> Name:
        res = self.resolve(node.id, node.ctx)
        assert not isinstance(
            res, ModuleRef
        ), f"Module {res.name} can only be used to access its attributes"
        node_cp = copy(node)
        node_cp.id = res
        return node_cp

    def resolve_module_attribute(self, node: AST):
        """The ModuleRef or global name an attribute access on a module refers to, if any"""
        if isinstance(node, Name):
            if isinstance(node.ctx, Load) and not any(
                node.id in s for s in self.scopes
            ):
                res = self.module.ns.get(node.id)
                if isinstance(res, ModuleRef):
                    return res
            return None
        if isinstance(node, Attribute):
            base = self.resolve_module_attribute(node.value)
            if base is None:
                return None
            return base.attribute(node.attr)
        return None

    def visit_Attribute(self, node: Attribute) -> AST:
        base = self.resolve_module_attribute(node.value)
        if base is None:
            return self.generic_visit(node)
        assert isinstance(
            node.ctx, Load
        ), f"Attributes of module {base.name} can not be assigned"
        res = base.attribute(node.attr)
        assert not isinstance(
            res, ModuleRef
        ), f"Module {res.name} can only be used to access its attributes"
        return ast.copy_location(Name(id=res, ctx=Load()), node)

    def visit_Constant(self, node: Constant) -> Constant:
        # forward references in annotations
        if (
            self.in_annotation
            and isinstance(node.value, str)
            and node.value.isidentifier()
        ):
            res = self.resolve(node.value, Load())
            if isinstance(res, str):
                return ast.copy_location(Constant(res), node)
        return node

    def visit_annotation(self, node):
        if node is None:
            return None
        prev = self.in_annotation
        self.in_annotation = True
        res = self.visit(node)
        self.in_annotation = prev
        return res

    def visit_arg(self, node: arg) -> arg:
        node_cp = copy(node)
        node_cp.annotation = self.visit_annotation(node.annotation)
        return node_cp

    def visit_AnnAssign(self, node: AnnAssign) -> AnnAssign:
        node_cp = copy(node)
        node_cp.annotation = self.visit_annotation(node.annotation)
        node_cp.target = self.visit(node.target)
        node_cp.value = self.visit(node.value) if node.value is not None else None
        return node_cp

    def visit_FunctionDef(self, node: FunctionDef, method: bool = False) -> AST:
        node_cp = copy(node)
        if not method:
            node_cp.name = self.resolve(node.name, Store())
        node_cp.decorator_list = [self.visit(d) for d in node.decorator_list]
        node_cp.args = copy(node.args)
        node_cp.args.defaults = [self.visit(d) for d in node.args.defaults]
        node_cp.args.kw_defaults = [
            self.visit(d) if d is not None else None for d in node.args.kw_defaults
        ]
        for field_name in ("posonlyargs", "args", "kwonlyargs"):
            setattr(
                node_cp.args,
                field_name,
                [self.visit(a) for a in getattr(node.args, field_name)],
            )
        node_cp.returns = self.visit_annotation(node.returns)
        self.scopes.append(
            set(bound_names(node.body, function_arg_names(node), include_imports=True))
        )
        node_cp.body = [self.visit(s) for s in node.body]
        self.scopes.pop()
        return node_cp

    def visit_ClassDef(self, node: ClassDef) -> ClassDef:
        node_cp = copy(node)
        node_cp.name = self.resolve(node.name, Store())
        node_cp.bases = [self.visit(b) for b in node.bases]
        node_cp.keywords = [self.visit(k) for k in node.keywords]
        node_cp.decorator_list = [self.visit(d) for d in node.decorator_list]
        body = []
        for s in node.body:
            if isinstance(s, FunctionDef):
                # methods are attributes, they keep their names
                body.append(self.visit_FunctionDef(s, method=True))
            elif isinstance(s, AnnAssign):
                # record fields: only the annotation refers to names
                s_cp = copy(s)
                s_cp.annotation = self.visit_annotation(s.annotation)
                s_cp.value = self.visit(s.value) if s.value is not None else None
                body.append(s_cp)
            elif isinstance(s, Assign):
                # class attributes like CONSTR_ID
                s_cp = copy(s)
                s_cp.value = self.visit(s.value)
                body.append(s_cp)
            else:
                body.append(self.visit(s))
        node_cp.body = body
        return node_cp

    def visit_comprehension_scope(self, node):
        node_cp = copy(node)
        generators = [copy(g) for g in node.generators]
        # the first iterable is evaluated in the enclosing scope
        generators[0].iter = self.visit(node.generators[0].iter)
        targets = set()
        for g in node.generators:
            for n in ast.walk(g.target):
                if isinstance(n, Name):
                    targets.add(n.id)
        self.scopes.append(targets)
        for i, g in enumerate(generators):
            g.target = self.visit(g.target)
            if i > 0:
                g.iter = self.visit(g.iter)
            g.ifs = [self.visit(c) for c in g.ifs]
        node_cp.generators = generators
        for field_name in ("elt", "key", "value"):
            if hasattr(node, field_name):
                setattr(node_cp, field_name, self.visit(getattr(node, field_name)))
        self.scopes.pop()
        return node_cp

    visit_ListComp = visit_comprehension_scope
    visit_SetComp = visit_comprehension_scope
    visit_DictComp = visit_comprehension_scope
    visit_GeneratorExp = visit_comprehension_scope

    def visit_Lambda(self, node: Lambda) -> Lambda:
        node_cp = copy(node)
        self.scopes.append(set(function_arg_names(node)))
        node_cp.body = self.visit(node.body)
        self.scopes.pop()
        return node_cp


class ResolveUPLCFiles(NodeTransformer):
    """Resolves UPLC files of @wraps_uplc(file=...) relative to the file containing the function"""

    def __init__(self, filename):
        self.filename = filename

    def visit_FunctionDef(self, node: FunctionDef) -> FunctionDef:
        for decorator in node.decorator_list:
            if not (
                isinstance(decorator, Call)
                and isinstance(decorator.func, Name)
                and decorator.func.id == "wraps_uplc"
            ):
                continue
            for keyword in decorator.keywords:
                if keyword.arg != "file":
                    continue
                assert isinstance(keyword.value, Constant) and isinstance(
                    keyword.value.value, str
                ), "The file of @wraps_uplc must be a string literal"
                path = pathlib.Path(keyword.value.value)
                if not path.is_absolute():
                    base = (
                        pathlib.Path(self.filename).parent
                        if self.filename
                        else pathlib.Path(".")
                    )
                    keyword.value = Constant(str(base.absolute().joinpath(path)))
        return self.generic_visit(node)


class Linker:
    def __init__(self, main_filename=None):
        self.modules: typing.Dict[pathlib.Path, LinkedModule] = {}
        self.body: typing.List[stmt] = []
        self.implicit = implicit_names()
        self.main_filename = main_filename

    def search_paths(self, filename):
        """As in Python, the directory of the main contract is searched; also the directory of the importing module"""
        paths = list(sys.path)
        for f in (filename, self.main_filename):
            if f:
                paths.insert(0, str(pathlib.Path(f).parent.absolute()))
        return paths

    def load(self, spec, location: AST) -> LinkedModule:
        """Links the module of the spec (once) and returns it"""
        if spec.origin is None:
            raise ImportError(f"Module {spec.name!r} has no Python source file")
        module_file = pathlib.Path(spec.origin)
        if module_file.suffix == ".pyc":
            module_file = module_file.with_suffix(".py")
        module_file = module_file.resolve()
        assert (
            module_file.suffix == ".py"
        ), "The import must import a single python file."
        if module_file in self.modules:
            return self.modules[module_file]
        tree = parse(module_file.read_text(), filename=module_file.name)
        package = (
            spec.name
            if spec.submodule_search_locations is not None
            else spec.name.rpartition(".")[0]
        )
        body = self.link(tree, spec.name, str(module_file), package, is_main=False)
        for s in body:
            # point errors in imported modules to the import statement
            RewriteLocation(location).visit(s)
        self.body.extend(body)
        return self.modules[module_file]

    def resolve_spec(self, name: str, level: int, package, filename):
        import_name = "." * level + name
        return find_module_spec(import_name, package, self.search_paths(filename))

    def link(
        self,
        tree: Module,
        name: str,
        filename,
        package,
        is_main: bool,
    ) -> typing.List[stmt]:
        """Links the module and returns its statements (with resolved names)"""
        ResolveUPLCFiles(filename).visit(tree)
        module = LinkedModule(name=name, is_main=is_main)
        if not is_main:
            self.modules[pathlib.Path(filename).resolve()] = module
        for n in ast.walk(tree):
            defined = (
                n.id
                if isinstance(n, Name) and isinstance(n.ctx, Store)
                else n.name if isinstance(n, (FunctionDef, ClassDef)) else None
            )
            assert (
                defined is None or MANGLE_SEPARATOR not in defined
            ), f"Names may not contain {MANGLE_SEPARATOR!r} (reserved for imported definitions), found {defined!r}"
        for local in bound_names(tree.body):
            if local == "__all__":
                continue
            if not is_main:
                from .rewrite_forbidden_overwrites import (
                    FORBIDDEN_NAMES,
                    ForbiddenOverwriteError,
                )

                if local in FORBIDDEN_NAMES:
                    raise ForbiddenOverwriteError(
                        f"It is not allowed to overwrite name {local}"
                    )
            module.own[local] = local if is_main else mangle(local, name)
            # visible to cyclic imports of this module
            module.ns[local] = module.own[local]
        statements = []
        for s in tree.body:
            if isinstance(s, (Import, ImportFrom)):
                keep = self.bind_import(module, s, package, filename)
                if keep:
                    statements.append(s)
                continue
            if (
                isinstance(s, Assign)
                and len(s.targets) == 1
                and isinstance(s.targets[0], Name)
                and s.targets[0].id == "__all__"
            ):
                assert isinstance(s.value, (List, Tuple)) and all(
                    isinstance(e, Constant) and isinstance(e.value, str)
                    for e in s.value.elts
                ), "__all__ must be a list of string literals"
                module.all = [e.value for e in s.value.elts]
                continue
            # the latest binding of a name determines what it refers to
            for local in bound_names([s]):
                module.ns[local] = module.own[local]
            statements.append(s)
        for s in ast.walk(tree):
            if (
                isinstance(s, (Import, ImportFrom))
                and not any(s is t for t in tree.body)
                and not (isinstance(s, ImportFrom) and s.module in SPECIAL_IMPORTS)
            ):
                raise SyntaxError(
                    "Imports of modules other than the special modules are only allowed at the top level of a module"
                )
        resolver = NameResolver(module, self.implicit)
        resolved = [
            s if isinstance(s, ImportFrom) else resolver.visit(s) for s in statements
        ]
        module.linking = False
        return resolved

    def bind_import(self, module: LinkedModule, node, package, filename) -> bool:
        """Binds the names of the import in the module, returns whether to keep the statement"""
        if isinstance(node, ImportFrom) and node.module in SPECIAL_IMPORTS:
            for n in node.names:
                assert (
                    n.name != "*"
                ), f"Star imports from {node.module} are not supported"
                local = n.asname or n.name
                module.ns[local] = local
            return True
        if isinstance(node, Import):
            for n in node.names:
                assert (
                    n.name not in SPECIAL_IMPORTS
                ), f"Import names from {n.name} with 'from {n.name} import ...'"
                spec = self.resolve_spec(n.name, 0, package, filename)
                leaf = ModuleRef(name=n.name, module=self.load(spec, node))
                if n.asname is not None:
                    module.ns[n.asname] = leaf
                    continue
                # import a.b.c binds the package a, with the submodules as attributes
                parts = n.name.split(".")
                if len(parts) == 1:
                    module.ns[parts[0]] = leaf
                    continue
                top = module.ns.get(parts[0])
                if not isinstance(top, ModuleRef):
                    top = ModuleRef(name=parts[0])
                    module.ns[parts[0]] = top
                ref = top
                for i, part in enumerate(parts[1:-1], start=1):
                    ref = ref.children.setdefault(
                        part, ModuleRef(name=".".join(parts[: i + 1]))
                    )
                ref.children[parts[-1]] = leaf
            return False
        # from m import ...
        spec = self.resolve_spec(node.module or "", node.level, package, filename)
        if len(node.names) == 1 and node.names[0].name == "*":
            imported = self.load(spec, node)
            for local, value in imported.exports().items():
                module.ns[local] = value
            return False
        imported = None
        for n in node.names:
            local = n.asname or n.name
            if spec.submodule_search_locations is not None:
                # importing a submodule of a package does not require the package itself
                try:
                    sub_spec = find_module_spec(
                        f"{spec.name}.{n.name}", None, self.search_paths(filename)
                    )
                except ModuleNotFoundError:
                    sub_spec = None
                if sub_spec is not None:
                    module.ns[local] = ModuleRef(
                        name=sub_spec.name, module=self.load(sub_spec, node)
                    )
                    continue
            if imported is None:
                imported = self.load(spec, node)
            if n.name not in imported.ns:
                state = " (circular import)" if imported.linking else ""
                raise ImportError(
                    f"cannot import name {n.name!r} from {imported.name!r}{state}"
                )
            module.ns[local] = imported.ns[n.name]
        return False


class RewriteImport(CompilingNodeTransformer):
    step = "Resolving imports"

    def __init__(self, filename=None, package=None):
        self.filename = filename
        self.package = package

    def visit_Module(self, node: Module) -> Module:
        linker = Linker(self.filename)
        main = linker.link(node, "__main__", self.filename, self.package, is_main=True)
        node_cp = copy(node)
        node_cp.body = linker.body + main
        return node_cp
