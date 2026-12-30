"""google/textfsm#154: a Value regex that ends in an escaped backslash.

textfsm 2.1.1 rejects any Value regex whose closing parenthesis follows a
backslash, so `Value beer (boo\\\\)`, where `\\\\` is an escaped backslash and
the parenthesis is not escaped, raises TextFSMTemplateError. Fixed in textfsm
2.1.2, which counts the backslashes: only an odd number escapes the
parenthesis. textfsm2 follows 2.1.2.
"""

import io
from types import ModuleType

ISSUE = 154
TITLE = "Escaped backslash at the end of a Value regex is rejected"
EXPECTED = {
    "2.1.1": "TextFSMTemplateError",
    "2.1.2": "[['boo\\\\']]",
    "main": "[['boo\\\\']]",
    "textfsm2": "[['boo\\\\']]",
    "textfsm2-opt-out": "[['boo\\\\']]",
}

TEMPLATE = "Value beer (boo\\\\)\n\nStart\n  ^${beer} -> Record\n"


def observe(textfsm: ModuleType) -> str:
    try:
        fsm = textfsm.TextFSM(io.StringIO(TEMPLATE))
    except textfsm.TextFSMTemplateError:
        return "TextFSMTemplateError"
    return repr(fsm.ParseText("boo\\\n"))


if __name__ == "__main__":
    import _impl

    print(observe(_impl.load()))
