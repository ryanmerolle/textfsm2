"""google/textfsm#164: CliTable.ParseCmd(templates=[...]).

ParseCmd documents `templates` as a "string list of templates", but textfsm
2.1.1 and 2.1.2 call .split(':') on it, so a Python list raises
AttributeError. Fixed on main (unreleased): a list of names works like the
':'-separated string. textfsm2 follows main: it only adds an accepted input.
"""

import importlib
import tempfile
from pathlib import Path
from types import ModuleType

ISSUE = 164
TITLE = "CliTable.ParseCmd() rejects a list of template names"
EXPECTED = {
    "2.1.1": "AttributeError",
    "2.1.2": "AttributeError",
    "main": "'Col1, Col2\\na, b\\n'",
    "textfsm2": "'Col1, Col2\\na, b\\n'",
    "textfsm2-opt-out": "'Col1, Col2\\na, b\\n'",
}

INDEX = "Template, Command\ntemplateA, sh[[ow]] ver[[sion]]\n"
TEMPLATE = "Value Col1 (\\S+)\nValue Col2 (\\S+)\n\nStart\n  ^${Col1} ${Col2} -> Record\n"


def observe(textfsm: ModuleType) -> str:
    clitable = importlib.import_module(f"{textfsm.__name__}.clitable")
    # CliTable keeps the index file open (as upstream does), which Windows
    # will not let the temporary directory delete.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        Path(tmp, "index").write_text(INDEX, encoding="utf-8")
        Path(tmp, "templateA").write_text(TEMPLATE, encoding="utf-8")
        table = clitable.CliTable("index", tmp)
        try:
            table.ParseCmd("a b\n", templates=["templateA"])
        except AttributeError:
            return "AttributeError"
        return repr(table.table)


if __name__ == "__main__":
    import _impl

    print(observe(_impl.load()))
