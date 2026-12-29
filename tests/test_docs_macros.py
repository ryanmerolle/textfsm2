"""scripts/docs_macros.py: the API reference tables built from the source."""

import importlib.util
import sys
from pathlib import Path

import pytest
import textfsm2
from textfsm2 import _core, clitable, terminal, texttable

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "docs_macros.py"
if not SCRIPT.is_file():  # not in the sdist
    pytest.skip("needs scripts/ (a git checkout)", allow_module_level=True)
_spec = importlib.util.spec_from_file_location("docs_macros", SCRIPT)
assert _spec is not None and _spec.loader is not None
docs_macros = importlib.util.module_from_spec(_spec)
sys.modules["docs_macros"] = docs_macros  # dataclasses look the module up by name
_spec.loader.exec_module(docs_macros)


def test_core_table_lists_the_public_extension_functions() -> None:
    listed = {entry.name for entry in docs_macros.core_functions()}
    public = {
        name
        for name in dir(_core)
        if not name.startswith("_")
        and callable(getattr(_core, name))
        and not isinstance(getattr(_core, name), type)
    }
    assert listed == public - docs_macros.CORE_INTERNAL


def test_core_table_shows_signature_and_docstring() -> None:
    table = docs_macros.core_functions_table()
    assert "| `set_cache_size(size: int) -> None` |" in table
    assert "`(hits, misses, currsize, maxsize)`" in table


def test_exceptions_table_lists_every_exception_class() -> None:
    listed = {entry.name for entry in docs_macros.exceptions()}
    modules = {
        "parser": textfsm2.parser,
        "clitable": clitable,
        "texttable": texttable,
        "terminal": terminal,
    }
    actual = {
        f"textfsm2.{name}.{attr}"
        for name, module in modules.items()
        for attr, value in vars(module).items()
        if isinstance(value, type)
        and issubclass(value, BaseException)
        and value.__module__ == module.__name__
    }
    assert listed == actual


def test_exceptions_table_names_the_base_and_marks_fsm_actions() -> None:
    rows = docs_macros.exceptions_table().splitlines()
    assert any(
        row.startswith("| `textfsm2.parser.TextFSMTemplateError` | `parser.Error` |")
        for row in rows
    )
    skip = next(row for row in rows if "`textfsm2.parser.SkipRecord`" in row)
    assert "never raised to callers" in skip
