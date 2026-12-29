"""Macros for the Zensical docs site (`[project.plugins.macros]` in zensical.toml).

- `{{ core_functions_table() }}` lists the public functions of the Rust extension from its
  stubs (`python/textfsm2/_core.pyi`): signature and docstring.
- `{{ exceptions_table() }}` lists every exception class in the `textfsm2` modules, with its
  base class and docstring.

Both read the source with `ast` and import nothing, so the docs build needs neither the
compiled extension nor anything beyond Zensical. Only pages with `render_macros: true` in
their front matter are rendered.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "python" / "textfsm2"
CORE_STUBS = PACKAGE / "_core.pyi"
# The modules whose exceptions users can catch, in the order the reference lists them.
EXCEPTION_MODULES = ("parser", "clitable", "texttable", "terminal")
# Public in the stubs but called only by textfsm2.parser, not by users.
CORE_INTERNAL = frozenset({"compile_template"})
# Raised inside the FSM to change state, never out of ParseText (parser.py says so).
FSM_ACTIONS = frozenset({"FSMAction", "SkipRecord", "SkipValue"})


@dataclass(frozen=True)
class Entry:
    """One row of a generated table."""

    name: str
    detail: str
    doc: str


def define_env(env: Any) -> None:  # noqa: ANN401 (the macros plugin's environment object)
    """Register the macros with Zensical's macros plugin."""
    env.macro(core_functions_table)
    env.macro(exceptions_table)


def core_functions_table() -> str:
    """Markdown table of the public functions in the extension's stubs."""
    rows = [f"| `{entry.name}{entry.detail}` | {_cell(entry.doc)} |" for entry in core_functions()]
    return "\n".join(["| Function | Behaviour |", "|---|---|", *rows])


def exceptions_table() -> str:
    """Markdown table of the exceptions in each public module."""
    rows = [f"| `{entry.name}` | `{entry.detail}` | {_cell(entry.doc)} |" for entry in exceptions()]
    return "\n".join(["| Exception | Base | Raised for |", "|---|---|---|", *rows])


def core_functions() -> list[Entry]:
    """Public module-level functions of `_core.pyi`, in source order."""
    tree = ast.parse(CORE_STUBS.read_text(encoding="utf-8"))
    return [
        Entry(node.name, _signature(node), _summary(node))
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and not node.name.startswith("_")
        and node.name not in CORE_INTERNAL
    ]


def exceptions() -> list[Entry]:
    """Exception classes of each module in `EXCEPTION_MODULES`, in source order."""
    entries: list[Entry] = []
    for module in EXCEPTION_MODULES:
        tree = ast.parse((PACKAGE / f"{module}.py").read_text(encoding="utf-8"))
        names = {node.name for node in tree.body if isinstance(node, ast.ClassDef)}
        errors: set[str] = set()
        for node in tree.body:
            if not isinstance(node, ast.ClassDef) or not node.bases:
                continue
            base = ast.unparse(node.bases[0])
            if base != "Exception" and base not in errors:
                continue
            errors.add(node.name)
            doc = _summary(node)
            if node.name in FSM_ACTIONS:
                doc += " Internal: handled by the FSM, never raised to callers."
            entries.append(
                Entry(
                    f"textfsm2.{module}.{node.name}",
                    f"{module}.{base}" if base in names else base,
                    doc,
                ),
            )
    return entries


def _signature(node: ast.FunctionDef) -> str:
    args = ast.unparse(node.args)
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"({args}){returns}"


def _summary(node: ast.FunctionDef | ast.ClassDef) -> str:
    doc = ast.get_docstring(node)
    if not doc:
        msg = f"{node.name} has no docstring: the docs reference is built from it"
        raise ValueError(msg)
    return doc.split("\n\n", 1)[0].replace("\n", " ")


def _cell(text: str) -> str:
    # reST double backticks in the docstrings become Markdown code spans.
    return text.replace("``", "`").replace("|", "\\|")
