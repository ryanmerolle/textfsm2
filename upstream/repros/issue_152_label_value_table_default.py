"""google/textfsm#152: LabelValueTable() without labels.

LabelValueTable() is documented to label rows by the first column, but
textfsm 2.1.1 uses the first column's name as the label list itself, a
string, and checks each character: any first column name longer than one
character raises TableError. Fixed in textfsm 2.1.2. textfsm2 follows it.
"""

from types import ModuleType

ISSUE = 152
TITLE = "LabelValueTable() default label raises TableError"
EXPECTED = {
    "2.1.1": "TableError: Invalid label prefix: I.",
    "2.1.2": "ok",
    "main": "ok",
    "textfsm2": "ok",
    "textfsm2-opt-out": "ok",
}


def observe(textfsm: ModuleType) -> str:
    table = textfsm.texttable.TextTable()
    table.header = ("Interface", "Status")
    table.Append(("ge-0/0/0", "up"))
    try:
        table.LabelValueTable()
    except textfsm.texttable.TableError as exc:
        return f"TableError: {exc}"
    return "ok"


if __name__ == "__main__":
    import _impl

    print(observe(_impl.load()))
