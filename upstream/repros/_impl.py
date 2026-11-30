"""Imports the textfsm a repro runs against.

`python repro.py` uses whatever `import textfsm` finds (put an upstream
checkout on PYTHONPATH); `python repro.py --textfsm2` uses textfsm2.
`upstream/run.py` runs every repro against every implementation.
"""

import importlib
import sys
from types import ModuleType


def load() -> ModuleType:
    """The textfsm package, with the submodules the repros use imported."""
    name = "textfsm2" if "--textfsm2" in sys.argv[1:] else "textfsm"
    package = importlib.import_module(name)
    for sub in ("parser", "texttable"):
        importlib.import_module(f"{name}.{sub}")
    return package
