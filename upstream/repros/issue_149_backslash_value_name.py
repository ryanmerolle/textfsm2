"""google/textfsm#149: a backslash in a Value name.

textfsm 2.1.1 passes the Value name to re.sub() as part of the replacement
string, so `Value beer\\ol1 (\\S+)` fails with a raw re.error (bad escape)
instead of a template error. Fixed in textfsm 2.1.2 by rejecting the name with
TextFSMTemplateError. textfsm2 follows 2.1.2.
"""

import io
import re
from types import ModuleType

ISSUE = 149
TITLE = "Backslash in a Value name raises re.error"
EXPECTED = {
    "2.1.1": "re.error",
    "2.1.2": "TextFSMTemplateError",
    "main": "TextFSMTemplateError",
    "textfsm2": "TextFSMTemplateError",
    "textfsm2-opt-out": "TextFSMTemplateError",
}

TEMPLATE = "Value beer\\ol1 (\\S+)\n\nStart\n  ^${beer\\ol1}\n"


def observe(textfsm: ModuleType) -> str:
    try:
        textfsm.TextFSM(io.StringIO(TEMPLATE))
    except textfsm.TextFSMTemplateError:
        return "TextFSMTemplateError"
    except re.error:
        return "re.error"
    return "accepted"


if __name__ == "__main__":
    import _impl

    print(observe(_impl.load()))
