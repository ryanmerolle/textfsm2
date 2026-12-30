"""google/textfsm#162: paging empty text.

terminal.Pager computes how far through the text it is as a percentage of
the number of lines, so paging empty text divides by zero in textfsm 2.1.1
and 2.1.2. Fixed on main (unreleased): empty text is 100% shown. textfsm2
follows main, a plain bug fix that cannot change a parse result.
"""

import contextlib
import importlib
import io
from types import ModuleType

ISSUE = 162
TITLE = "Paging empty text raises ZeroDivisionError"
EXPECTED = {
    "2.1.1": "ZeroDivisionError",
    "2.1.2": "ZeroDivisionError",
    "main": "(0, 100.0, 0)",
    "textfsm2": "(0, 100.0, 0)",
    "textfsm2-opt-out": "(0, 100.0, 0)",
}


def observe(textfsm: ModuleType) -> str:
    terminal = importlib.import_module(f"{textfsm.__name__}.terminal")
    pager = terminal.Pager("")
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            shown = pager._Display(0, 2)
    except ZeroDivisionError:
        return "ZeroDivisionError"
    return repr(shown)


if __name__ == "__main__":
    import _impl

    print(observe(_impl.load()))
