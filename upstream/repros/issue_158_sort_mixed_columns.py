"""google/textfsm#158: sorting a table whose column mixes numbers and text.

TextTable.sort() sorts each column as a number where it can, so in textfsm
2.1.1 a column holding both '1500' and 'auto' compares a float with a str
and raises TypeError (as does a List value, which float() rejects with
TypeError rather than ValueError). Fixed in textfsm 2.1.2: numbers sort
before other values. textfsm2 follows 2.1.2.
"""

from types import ModuleType

ISSUE = 158
TITLE = "Sorting a column of numbers and text raises TypeError"
EXPECTED = {
    "2.1.1": "TypeError",
    "2.1.2": "['1500', '9000', 'auto']",
    "main": "['1500', '9000', 'auto']",
    "textfsm2": "['1500', '9000', 'auto']",
    "textfsm2-opt-out": "['1500', '9000', 'auto']",
}


def observe(textfsm: ModuleType) -> str:
    table = textfsm.texttable.TextTable()
    table.header = ("Interface", "MTU")
    for mtu in ("auto", "9000", "1500"):
        table.Append(("eth0", mtu))
    try:
        table.sort()
    except TypeError:
        return "TypeError"
    return repr([row["MTU"] for row in table])


if __name__ == "__main__":
    import _impl

    print(observe(_impl.load()))
