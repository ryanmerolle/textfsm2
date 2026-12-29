"""google/textfsm#153: `textfsm --help` from the installed console script.

textfsm 2.1.1 sets the help message only under `if __name__ == '__main__':`,
but the console script calls parser.main() directly, so `--help` raises
NameError. Fixed in textfsm 2.1.2. textfsm2 follows it.
"""

import contextlib
import io
from types import ModuleType

ISSUE = 153
TITLE = "`textfsm --help` raises NameError"
EXPECTED = {
    "2.1.1": "NameError",
    "2.1.2": "returns 0 and prints the usage",
    "main": "returns 0 and prints the usage",
    "textfsm2": "returns 0 and prints the usage",
    "textfsm2-opt-out": "returns 0 and prints the usage",
}


def observe(textfsm: ModuleType) -> str:
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = textfsm.parser.main(["textfsm", "--help"])
    except NameError:
        return "NameError"
    usage = "prints the usage" if "[--help]" in out.getvalue() else "prints nothing"
    return f"returns {code} and {usage}"


if __name__ == "__main__":
    import _impl

    print(observe(_impl.load()))
