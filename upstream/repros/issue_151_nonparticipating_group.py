"""google/textfsm#151: a Value whose group did not take part in the match.

When a rule matches through an alternation branch without the Value's group
(`^$boo|zz`), textfsm 2.1.1 assigns None: List values gain a literal None
and Filldown memory is wiped. textfsm 2.1.2 (and main) leave the Value
unchanged.

The fix was released in textfsm 2.1.2 but breaks 28 tests of ntc-templates
9.4.0, whose reference data still expects 2.1.1's results, so textfsm2 keeps
the 2.1.1 behaviour by default; TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=1 (or
TextFSM.SKIP_NONPARTICIPATING_GROUPS) opts in to 2.1.2's
(docs/explanation/compatibility.md).
"""

import io
from types import ModuleType

ISSUE = 151
TITLE = "Non-participating alternation group assigns None"
EXPECTED = {
    "2.1.1": "[[['one', None], '']]",
    "2.1.2": "[[['one'], '']]",
    "main": "[[['one'], '']]",
    "textfsm2": "[[['one', None], '']]",
    "textfsm2-opt-in": "[[['one'], '']]",
}

# From upstream's testAlternationWithoutValueGroup.
TEMPLATE = "Value List boo (on.)\nValue hoo (tw.)\n\nStart\n  ^$boo\n  ^$boo|zz -> Next.Record\n"


def observe(textfsm: ModuleType) -> str:
    return repr(textfsm.TextFSM(io.StringIO(TEMPLATE)).ParseText("one\nzz"))


if __name__ == "__main__":
    import _impl

    print(observe(_impl.load()))
