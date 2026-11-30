"""`_core.pyi` is hand-written: keep it in step with the compiled module.

ty and pyrefly type-check against the stub, never the extension, so a stub
that drifts from src/lib.rs (a missing method, a renamed parameter) passes
every lint. These tests compare the two: the same names, the same parameters
(names, order, kinds, which have defaults), properties where the extension
has getters, and `@final` where the class cannot be subclassed.
"""

import ast
import inspect
from collections.abc import Callable
from pathlib import Path

import pytest
import textfsm2
from textfsm2 import _core

STUB = ast.parse((Path(textfsm2.__file__).parent / "_core.pyi").read_text(encoding="utf-8"))
Function = ast.FunctionDef | ast.AsyncFunctionDef

CLASSES = {n.name: n for n in STUB.body if isinstance(n, ast.ClassDef)}
FUNCTIONS = {n.name: n for n in STUB.body if isinstance(n, ast.FunctionDef)}
# Annotated module attributes (`__version__: str`), but not type aliases:
# `ValueDesc: TypeAlias = ...` exists only for type checkers.
ATTRIBUTES = {
    n.target.id
    for n in STUB.body
    if isinstance(n, ast.AnnAssign)
    and isinstance(n.target, ast.Name)
    and ast.unparse(n.annotation) != "TypeAlias"
}


def _decorators(node: Function | ast.ClassDef) -> set[str]:
    return {ast.unparse(d) for d in node.decorator_list}


def _runtime_names() -> set[str]:
    return {name for name in dir(_core) if not (name.startswith("__") and name.endswith("__"))} | {
        "__version__"
    }


def _stub_params(node: Function, *, method: bool) -> list[tuple[str, str, bool]]:
    """(name, kind, has default) per parameter, `self`/`cls` left out."""
    args = node.args
    positional = [*args.posonlyargs, *args.args]
    defaults = [False] * (len(positional) - len(args.defaults)) + [True] * len(args.defaults)
    params = [
        (
            a.arg,
            "POSITIONAL_ONLY" if i < len(args.posonlyargs) else "POSITIONAL_OR_KEYWORD",
            d,
        )
        for i, (a, d) in enumerate(zip(positional, defaults, strict=True))
    ]
    if args.vararg:
        params.append((args.vararg.arg, "VAR_POSITIONAL", False))
    params += [
        (a.arg, "KEYWORD_ONLY", d is not None)
        for a, d in zip(args.kwonlyargs, args.kw_defaults, strict=True)
    ]
    if args.kwarg:
        params.append((args.kwarg.arg, "VAR_KEYWORD", False))
    return params[1:] if method else params


def _runtime_params(obj: Callable[..., object], *, method: bool) -> list[tuple[str, str, bool]]:
    sig = inspect.signature(obj)
    params = [
        (p.name, p.kind.name, p.default is not inspect.Parameter.empty)
        for p in sig.parameters.values()
    ]
    return params[1:] if method else params


def _assert_same_params(
    stub: list[tuple[str, str, bool]],
    runtime: list[tuple[str, str, bool]],
    where: str,
) -> None:
    assert len(stub) == len(runtime), f"{where}: {stub} != {runtime}"
    for s, r in zip(stub, runtime, strict=True):
        if s[1] == "POSITIONAL_ONLY":
            # `/` in the stub: callers can only pass it by position, so the name
            # does not matter and a runtime that also accepts the keyword is fine.
            assert r[1] in ("POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD"), where
            assert s[2] == r[2], f"{where}: default of {s[0]!r}"
        else:
            assert s == r, f"{where}: {s} != {r}"


def test_same_module_names() -> None:
    stub = set(CLASSES) | set(FUNCTIONS) | ATTRIBUTES
    runtime = _runtime_names()
    assert not runtime - stub, f"missing from _core.pyi: {sorted(runtime - stub)}"
    assert not stub - runtime, f"not in the extension: {sorted(stub - runtime)}"


@pytest.mark.parametrize("name", sorted(FUNCTIONS))
def test_function_signature(name: str) -> None:
    _assert_same_params(
        _stub_params(FUNCTIONS[name], method=False),
        _runtime_params(getattr(_core, name), method=False),
        name,
    )


@pytest.mark.parametrize("name", sorted(CLASSES))
def test_class(name: str) -> None:
    node = CLASSES[name]
    cls = getattr(_core, name)
    bases = [ast.unparse(b) for b in node.bases]

    if bases:  # the exceptions: same base class
        assert [b.__name__ for b in cls.__bases__] == bases, name
        return

    # @final exactly when the extension refuses subclasses.
    try:
        type("Sub", (cls,), {})
        subclassable = True
    except TypeError:
        subclassable = False
    assert ("final" in _decorators(node)) == (not subclassable), name

    members = {n.name: n for n in node.body if isinstance(n, Function)}
    runtime = {k for k in vars(cls) if k not in ("__doc__", "__module__")}
    assert not runtime - set(members), (
        f"{name}: missing from _core.pyi: {sorted(runtime - set(members))}"
    )
    assert not set(members) - runtime, (
        f"{name}: not in the extension: {sorted(set(members) - runtime)}"
    )

    for member, fn in members.items():
        where = f"{name}.{member}"
        attr = inspect.getattr_static(cls, member)
        if "property" in _decorators(fn):
            assert inspect.isgetsetdescriptor(attr), f"{where}: not a getter"
        elif member == "__new__":
            # PyO3's __new__ takes (*args, **kwargs); the class has the signature.
            _assert_same_params(
                _stub_params(fn, method=True), _runtime_params(cls, method=False), where
            )
        else:
            assert not inspect.isgetsetdescriptor(attr), f"{where}: is a property"
            _assert_same_params(
                _stub_params(fn, method=True), _runtime_params(attr, method=True), where
            )
