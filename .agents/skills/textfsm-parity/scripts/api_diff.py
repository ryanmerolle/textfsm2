"""Compare textfsm2's public API with a google/textfsm checkout.

    uv run --no-sync python .agents/skills/textfsm-parity/scripts/api_diff.py \
        [--ref reference/textfsm]

Lists, for each module textfsm2 derives from textfsm (`textfsm`, `parser`,
`clitable`, `texttable`, `terminal`), every public name upstream defines that
textfsm2 lacks, and every function or method whose parameters (names, kinds,
defaults) differ; type annotations are ignored.
Names that only textfsm2 has are reported too, as information: textfsm2 may
add names, but must not drop or change upstream's. Exits 1 on a missing
name or a changed signature.

Each side is imported in its own interpreter (`python -P`), so `import
textfsm` finds only the checkout given with --ref.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

MODULES = ("", "parser", "clitable", "texttable", "terminal")

# Runs in a child interpreter; prints {module: {name: description}}.
PROBE = r"""
import importlib, inspect, json, sys

def default(value):
    # Classes and functions as defaults: compare by name, not module path.
    return getattr(value, "__qualname__", None) or repr(value)

def sig(obj):
    # Parameter names, kinds and defaults; annotations are ignored, since
    # textfsm2 adds type hints that upstream lacks.
    try:
        params = inspect.signature(obj).parameters.values()
    except (TypeError, ValueError):
        return "(?)"
    parts = []
    for p in params:
        part = {p.VAR_POSITIONAL: "*", p.VAR_KEYWORD: "**"}.get(p.kind, "") + p.name
        if p.kind == p.KEYWORD_ONLY:
            part = "kw:" + part
        if p.default is not p.empty:
            part += "=" + default(p.default)
        parts.append(part)
    return "(" + ", ".join(parts) + ")"

def describe(obj):
    if inspect.isclass(obj):
        kind = "exception" if issubclass(obj, BaseException) else "class"
        bases = ",".join(b.__name__ for b in obj.__bases__)
        return f"{kind}({bases})"
    if callable(obj):
        return "def" + sig(obj)
    return type(obj).__name__

package, modules = sys.argv[1], sys.argv[2:]
out = {}
for mod in modules:
    name = f"{package}.{mod}" if mod else package
    m = importlib.import_module(name)
    api = {}
    for attr in sorted(vars(m)):
        if attr.startswith("_"):
            continue
        obj = getattr(m, attr)
        if inspect.ismodule(obj):
            continue
        if getattr(obj, "__module__", name).split(".")[0] not in (package, "builtins"):
            continue  # re-exported from the standard library or elsewhere
        api[attr] = describe(obj)
        if inspect.isclass(obj):
            for meth, val in sorted(vars(obj).items()):
                if meth.startswith("_") and meth != "__init__":
                    continue
                key = f"{attr}.{meth}"
                if callable(val) or isinstance(val, (staticmethod, classmethod)):
                    api[key] = "def" + sig(getattr(obj, meth))
                elif isinstance(val, property):
                    api[key] = "property"
                else:
                    api[key] = type(val).__name__
    out[mod or "textfsm"] = api
print(json.dumps(out))
"""


def probe(package: str, pythonpath: str | None) -> dict[str, dict[str, str]]:
    """The public API of `package`, imported with only `pythonpath` on sys.path."""
    env_path = [pythonpath] if pythonpath else []
    res = subprocess.run(
        [sys.executable, "-P", "-c", PROBE, package, *MODULES],
        capture_output=True,
        text=True,
        check=True,
        env={"PYTHONPATH": ":".join(env_path), "PATH": ""},
    )
    return json.loads(res.stdout)


def main() -> int:
    """Print the differences; 1 if a name is missing or a signature changed."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ref", default="reference/textfsm", help="google/textfsm checkout")
    args = ap.parse_args()
    ref = Path(args.ref).resolve()
    if not (ref / "textfsm" / "parser.py").is_file():
        print(f"{ref} is not a textfsm checkout (make refs)", file=sys.stderr)
        return 2
    upstream = probe("textfsm", str(ref))
    ours = probe("textfsm2", None)
    problems = 0
    for mod, api in upstream.items():
        mine = ours.get(mod, {})
        for name, desc in api.items():
            if name not in mine:
                print(f"MISSING  {mod}.{name}: {desc}")
                problems += 1
            elif mine[name] != desc and desc.startswith("def") and "(?)" not in (desc, mine[name]):
                print(f"CHANGED  {mod}.{name}: upstream {desc}, textfsm2 {mine[name]}")
                problems += 1
        for name in sorted(set(mine) - set(api)):
            print(f"EXTRA    {mod}.{name}: {mine[name]}")
    print(f"\n{problems} missing or changed (upstream at {ref})")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
