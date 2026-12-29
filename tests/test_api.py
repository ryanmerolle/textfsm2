"""API compatibility and native-core behaviour."""

import contextlib
import copy
import importlib.util
import io
import os
import pickle
import re
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from typing import IO, Any, cast

import pytest
import textfsm2
import textfsm2 as textfsm
from textfsm2 import _core, clitable, texttable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

TEMPLATE = (
    "Value Required Interface (\\S+)\n"
    "Value Filldown Vrf (\\S+)\n"
    "Value List Addr (\\d+\\.\\d+\\.\\d+\\.\\d+)\n"
    "\n"
    "Start\n"
    "  ^VRF ${Vrf}\n"
    "  ^Interface ${Interface} -> Continue\n"
    "  ^\\s+inet ${Addr}\n"
    "  ^$$ -> Record\n"
)
TEXT = (
    "VRF red\nInterface eth0\n  inet 10.0.0.1\n  inet 10.0.0.2\n\n"
    "Interface eth1\n  inet 192.168.1.1\n\nVRF blue\nInterface lo\n\n"
)
EXPECTED = [
    ["eth0", "red", ["10.0.0.1", "10.0.0.2"]],
    ["eth1", "red", ["192.168.1.1"]],
    ["lo", "blue", []],
]


def fsm(template=TEMPLATE, **kwargs):
    return textfsm.TextFSM(io.StringIO(template), **kwargs)


def test_star_exports_match_reference():
    # textfsm2/__init__.py does `from textfsm2.parser import *` and
    # parser.py has no __all__, so module imports are re-exported too.
    public = sorted(n for n in dir(textfsm2) if not n.startswith("_"))
    for name in [
        "CopyableRegexObject",
        "Error",
        "FSMAction",
        "SkipRecord",
        "SkipValue",
        "TextFSM",
        "TextFSMError",
        "TextFSMOptions",
        "TextFSMRule",
        "TextFSMTemplateError",
        "TextFSMValue",
        "UsageError",
        "alias_textfsm",
        "getopt",
        "inspect",
        "main",
        "parser",
        "re",
        "string",
        "sys",
    ]:
        assert name in public
    assert textfsm2.__version__ == _core.__version__


def test_native_core_is_used():
    t = fsm()
    assert t._program is not None
    assert t.ParseText(TEXT) == EXPECTED
    assert t.header == ["Interface", "Vrf", "Addr"]
    assert t.GetValuesByAttrib("List") == ["Addr"]
    # The object model was never needed.
    assert "values" not in t.__dict__


def test_object_model_built_on_demand():
    t = fsm()
    t.ParseText(TEXT, eof=False)
    assert [v.name for v in t.values] == ["Interface", "Vrf", "Addr"]
    vrf = t._GetValue("Vrf")
    assert vrf is not None
    assert vrf.value == "blue"
    assert t._cur_state is t.states["Start"]

    assert str(t).startswith("Value Required Interface (\\S+)\n")
    # Parsing continues natively from the exported state.
    t.Reset()
    assert t.ParseText(TEXT) == EXPECTED


def test_python_fallbacks_give_same_results():
    class Options(textfsm.TextFSMOptions):
        pass

    class Hooked(textfsm.TextFSM):
        def _CheckRule(self, rule, line):
            return super()._CheckRule(rule, line)

    custom = fsm(options_class=Options)
    assert custom._program is None
    assert custom.ParseText(TEXT) == EXPECTED

    hooked = Hooked(io.StringIO(TEMPLATE))
    assert hooked._program is not None  # template still compiled natively
    assert hooked.ParseText(TEXT) == EXPECTED

    bytes_tpl = textfsm.TextFSM(io.BytesIO(TEMPLATE.encode()))
    assert bytes_tpl._program is None
    assert bytes_tpl.ParseText(TEXT) == EXPECTED


def test_custom_option_class_still_works():
    class Options(textfsm.TextFSMOptions):
        class Upper(textfsm.TextFSMOptions.OptionBase):
            def OnAssignVar(self):
                self.value.value = self.value.value.upper()

    t = fsm(
        "Value Upper A (\\w+)\n\nStart\n  ^${A} -> Record\n",
        options_class=Options,
    )
    assert t.ParseText("abc\nxyz\n") == [["ABC"], ["XYZ"]]


@pytest.mark.parametrize("materialize", [False, True])
def test_pickle_and_deepcopy_mid_parse(materialize):
    t = fsm()
    t.ParseText("VRF red\nInterface eth0\n  inet 10.0.0.1\n", eof=False)
    if materialize:
        _ = t.values  # builds the Python object model
    rest = "  inet 10.0.0.2\n\nInterface eth1\n  inet 192.168.1.1\n\n"
    for clone in (pickle.loads(pickle.dumps(t)), copy.deepcopy(t)):
        assert clone.ParseText(rest) == EXPECTED[:2]
    assert t.ParseText(rest) == EXPECTED[:2]


def test_errors_match_reference_messages():
    with pytest.raises(textfsm.TextFSMTemplateError) as exc:
        fsm("Value Foo (bar\n\nStart\n")
    assert str(exc.value) == "Value '(bar' must be contained within a '()' pair. Line 1."
    with pytest.raises(textfsm.TextFSMTemplateError) as exc:
        fsm("Value Foo (bar)\n\nStart\n  ^x -> Nowhere\n")
    assert str(exc.value) == "State 'Nowhere' not found, referenced in state 'Start'"
    with pytest.raises(textfsm.TextFSMTemplateError) as exc:
        fsm("Value filldown Foo (bar)\n\nStart\n")
    assert str(exc.value) == 'Unknown option "filldown" Line 1.'
    t = fsm('Value A (\\w+)\n\nStart\n  ^${A} -> Record\n  ^.* -> Error "oops"\n')
    with pytest.raises(textfsm.TextFSMError) as exc:
        t.ParseText("ok\n!!\nnever\n")
    assert str(exc.value) == 'Error: "oops". Rule Line: 5. Input Line: !!.'
    assert t._result == [["ok"]]  # rows before the error are kept, as before


def test_surrogates_fall_back_to_python():
    t = fsm("Value A (.+)\n\nStart\n  ^${A} -> Record\n")
    assert t.ParseText("a\ud800b\n") == [["a\ud800b"]]


def test_threads_parse_in_parallel():
    results = []

    def Work():
        for _ in range(50):
            results.append(fsm().ParseText(TEXT))

    threads = [threading.Thread(target=Work) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(results) == 400
    assert all(r == EXPECTED for r in results)


def test_template_cache():
    _core.cache_clear()
    fsm()
    fsm()
    hits, misses, size, _ = _core.cache_info()
    assert (hits, misses, size) == (1, 1, 1)
    _core.set_cache_size(0)
    try:
        assert fsm().ParseText(TEXT) == EXPECTED
        assert _core.cache_info()[2] == 0
    finally:
        _core.set_cache_size(128)


def test_template_cache_lru_eviction():
    tpl = lambda name: f"Value {name} (\\w+)\n\nStart\n  ^${{{name}}} -> Record\n"
    _core.cache_clear()
    _core.set_cache_size(2)
    try:
        fsm(tpl("A"))
        fsm(tpl("B"))
        fsm(tpl("A"))  # A is now most recently used; B is LRU
        fsm(tpl("C"))  # evicts B, keeps A and C
        hits_before = _core.cache_info()[0]
        fsm(tpl("A"))
        assert _core.cache_info()[0] == hits_before + 1
    finally:
        _core.set_cache_size(128)


def test_clear_all_record_hook_called_when_lazy():
    calls = []

    class HookedReset(textfsm.TextFSM):
        def _ClearAllRecord(self):
            calls.append("clear")
            super()._ClearAllRecord()

    t = HookedReset(io.StringIO("Value A (\\w+)\n\nStart\n  ^${A} -> Record\n"))
    assert calls == ["clear"]
    t.Reset()
    assert calls == ["clear", "clear"]


def test_hook_overrides_on_instance_and_patched_class(monkeypatch):
    tpl = "Value A (\\w+)\n\nStart\n  ^${A} -> Record\n"
    t1 = fsm(tpl)
    seen_instance = []
    orig = t1._CheckRule

    def inst_check(rule, line):
        seen_instance.append(line)
        return orig(rule, line)

    t1._CheckRule = inst_check  # type: ignore[method-assign]
    assert t1.ParseText("one\n") == [["one"]]
    assert seen_instance == ["one"]

    t2 = fsm(tpl)
    seen_class = []
    orig_cls = textfsm.TextFSM._CheckRule

    def cls_check(self, rule, line):
        seen_class.append(line)
        return orig_cls(self, rule, line)

    monkeypatch.setattr(textfsm.TextFSM, "_CheckRule", cls_check)
    assert t2.ParseText("two\n") == [["two"]]
    assert seen_class == ["two"]


@pytest.mark.parametrize("same_fsm", [False, True])
def test_option_callback_reading_lazy_fsm_does_not_deadlock(monkeypatch, same_fsm):
    # OnCreateOptions runs while _Materialize holds the module lock; a callback
    # that reads a lazy FSM (another one, or the one being built) materializes
    # again on the same thread and must not deadlock.
    other = fsm("Value B (\\w+)\n\nStart\n  ^${B} -> Record\n")
    orig = textfsm.TextFSMOptions.List.OnCreateOptions
    seen: list[list[str]] = []
    entered = []

    def reading_callback(self):
        # Read once: re-reading the FSM being built would recurse forever, as
        # it does without the lock.
        if not entered:
            entered.append(True)
            target = self.value.fsm if same_fsm else other
            seen.append([v.name for v in target.values])
        orig(self)

    monkeypatch.setattr(textfsm.TextFSMOptions.List, "OnCreateOptions", reading_callback)
    t = fsm()
    result: list[Any] = []

    def materialize_and_parse():
        _ = t.values
        # One object model, so parsing stays on the native path.
        assert t._NativeStateIndex() is not None
        result.append(t.ParseText(TEXT))

    worker = threading.Thread(target=materialize_and_parse, daemon=True)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive(), "nested materialization deadlocked"
    assert result == [EXPECTED]
    assert seen
    assert [v.name for v in t.values] == ["Interface", "Vrf", "Addr"]


def test_materialized_mutations_fall_back_to_python():
    tpl = "Value A (\\w+)\n\nStart\n  ^${A} -> Record\n"
    t1 = fsm(tpl)
    t1.states["Start"][0].record_op = "NoRecord"
    assert t1.ParseText("hi\n", eof=False) == []

    t2 = fsm(tpl)
    fd = textfsm.TextFSMOptions.Filldown(t2.values[0])
    fd.OnCreateOptions()
    t2.values[0].options.append(fd)
    assert t2.ParseText("hi\n", eof=False) == [["hi"]]
    assert t2.values[0].value == "hi"


@pytest.mark.parametrize("materialize", [False, True])
def test_deepcopy_nested_list_dicts_are_independent(materialize):
    tpl = "Value List L ((?P<k>\\w+):(?P<v>\\d+))\n\nStart\n  ^${L}\n"
    t = fsm(tpl)
    t.ParseText("a:1\n", eof=False)
    if materialize:
        _ = t.values
    clone = copy.deepcopy(t)
    r1 = t.ParseText("b:2\n")
    r2 = clone.ParseText("c:3\n")
    assert r1[0][0][0] is not r2[0][0][0]
    r1[0][0][0]["k"] = "mutated"
    assert r2[0][0][0] == {"k": "a", "v": "1"}


def test_surrogate_template_and_negative_max_name_len():
    t = fsm("Value A (\ud800)\n\nStart\n  ^${A} -> Record\n")
    assert t._program is None
    assert t.ParseText("\ud800\n") == [["\ud800"]]

    class NegMax(textfsm.TextFSM):
        MAX_NAME_LEN = -1

    with pytest.raises(textfsm.TextFSMTemplateError):
        NegMax(io.StringIO("Value A (\\w+)\n\nStart\n  ^${A} -> Record\n"))


def test_embedded_newline_in_rule_matches_python():
    class IterFile:
        def __init__(self, lines):
            self._lines = lines
            self._it = iter(lines)

        def __iter__(self):
            return self._it

        def __next__(self):
            return next(self._it)

        def seek(self, pos):
            self._it = iter(self._lines)

    t = textfsm.TextFSM(
        cast(
            "IO[Any]",
            IterFile(["Value A (\\w+)\n", "\n", "Start\n", "  ^a\nb -> Record\n"]),
        ),
    )
    assert t.states["Start"][0].match == "^a\nb -> Record"

    with pytest.raises(textfsm.TextFSMTemplateError):
        textfsm.TextFSM(
            cast(
                "IO[Any]",
                IterFile(
                    ["Value A (\\w+)\n", "\n", "Start\n", '  ^${A} -> Error "a\nb"\n'],
                ),
            ),
        )


def test_str_subclass_in_materialized_state_preserved():
    class TagStr(str):
        pass

    t = fsm("Value A (\\w+)\n\nStart\n  ^${A} -> Record\n")
    t.values[0].value = TagStr("keep")
    rows = t.ParseText("")
    assert rows == [["keep"]]
    assert type(rows[0][0]) is TagStr


def test_negative_env_setting_rejected():
    env = dict(os.environ, TEXTFSM_CACHE_SIZE="-1")
    res = subprocess.run(
        [sys.executable, "-c", "import textfsm2"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode != 0
    assert "ValueError" in res.stderr


def test_alias_textfsm_behaviour():
    script_ok = """
import io
import pickle
import textfsm2

textfsm2.alias_textfsm()
textfsm2.alias_textfsm()  # idempotent

import textfsm
from textfsm import clitable, parser, terminal, texttable

assert textfsm is textfsm2
assert parser is textfsm2.parser
assert clitable is textfsm2.clitable
assert terminal is textfsm2.terminal
assert texttable is textfsm2.texttable
assert clitable.__spec__.name == 'textfsm2.clitable'
assert isinstance(
  textfsm.TextFSM(io.StringIO('Value A (\\\\w+)\\n\\nStart\\n  ^${A} -> Record\\n')),
  textfsm2.TextFSM,
)
fsm = textfsm.TextFSM(io.StringIO('Value A (\\\\w+)\\n\\nStart\\n  ^${A} -> Record\\n'))
assert pickle.loads(pickle.dumps(fsm)).ParseText('hello\\n') == [['hello']]

try:
  import textfsm.no_such_module  # noqa: F401
except ModuleNotFoundError:
  pass
else:
  raise AssertionError('expected ModuleNotFoundError for missing submodule')
"""
    res = subprocess.run(
        [sys.executable, "-c", script_ok],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr

    script_already_imported = """
import sys
import types
import textfsm2

sys.modules['textfsm'] = types.ModuleType('textfsm')
try:
  textfsm2.alias_textfsm()
except RuntimeError as exc:
  assert 'already imported' in str(exc)
else:
  raise AssertionError('expected RuntimeError when textfsm is already imported')
"""
    res_err = subprocess.run(
        [sys.executable, "-c", script_already_imported],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_err.returncode == 0, res_err.stderr


def test_index_table_fast_index_and_invalidation(tmp_path):
    idx_file = tmp_path / "index"
    idx_file.write_text(
        "Template, Platform, Command\n"
        "t_wild.textfsm, .*, show special\n"
        "t_ios_xr.textfsm, cisco_ios_xr, show version\n"
        "t_ios.textfsm, cisco_ios, show version\n"
        "t_ios_sh.textfsm, cisco_ios, show int\n",
    )
    idx = clitable.IndexTable(file_path=str(idx_file))
    # Prefix overlap: cisco_ios_xr matches both .* (if cmd matched) and
    # cisco_ios (unanchored match!), so table order must be preserved.
    assert idx.GetRowMatch({"Platform": "cisco_ios_xr", "Command": "show version"}) == 2
    assert idx.GetRowMatch({"Platform": "cisco_ios", "Command": "show version"}) == 3
    assert idx.GetRowMatch({"Platform": "cisco_ios", "Command": "show int"}) == 4
    assert idx.GetRowMatch({"Platform": "juniper_junos", "Command": "show special"}) == 1
    assert idx.GetRowMatch({"Platform": "unknown", "Command": "nope"}) == 0

    # Mutate compiled table in-place: fast index must invalidate and pick it up.
    assert idx.compiled is not None
    idx.compiled[3]["Command"] = re.compile("show updated")
    assert idx.GetRowMatch({"Platform": "cisco_ios", "Command": "show version"}) == 0
    assert idx.GetRowMatch({"Platform": "cisco_ios", "Command": "show updated"}) == 3


def test_texttable_and_row_fast_paths():
    tbl = texttable.TextTable()
    tbl.header = ["A", "B"]
    tbl.Append(["one", ["x", 2]])
    tbl.Append((3, "four"))
    assert tbl[1]["A"] == "one"
    assert tbl[1]["B"] == ["x", "2"]
    assert tbl[2]["A"] == "3"
    assert tbl[1].get("missing", "fallback") == "fallback"
    with pytest.raises(IndexError):
        _ = tbl[1]["missing"]

    class TagStr(str):
        pass

    tbl.Append([TagStr("tagged"), "ok"])
    assert type(tbl[3]["A"]) is str


def test_state_dfa_and_parse_text_to_dicts_fast_path():
    tpl = (
        "Value A (\\w+)\n"
        "Value B (\\w+)\n\n"
        "Start\n"
        "  ^noop1$$\n"
        "  ^noop2$$\n"
        "  ^noop3$$\n"
        "  ^p ${A}\\b -> Continue\n"
        "  ^p \\w+ ${B}$$ -> Record\n"
        "  ^p ${A} -> Record\n"
    )
    t = fsm(tpl)
    lines = ["skip\n"] * 20 + ["p one two\n", "p three\n"]
    dicts = t.ParseTextToDicts("".join(lines))
    assert dicts == [
        {"A": "one", "B": "two"},
        {"A": "three", "B": ""},
    ]
    assert t._result == [["one", "two"], ["three", ""]]


# `[[a]` below is a deliberate edge case; CPython warns that it may become a
# nested set in a future version.
@pytest.mark.filterwarnings("ignore:Possible nested set:FutureWarning")
def test_validate_fast_parity_with_cpython():
    patterns = [
        r"(?P<A>\w+)\s+(?:foo|bar){1,3}?\.[a-z0-9_-]+$",
        r"flags={x}\{[a-][\]a]",
        r"(?P<A>x)(?P<A>y)",
        r"[z-a]",
        r"[\d-a]",
        r"*",
        r"\b+",
        r"a{2,1}",
        r"a{,}",
        r"a{,}*",
        r"(?i)abc",
        r"(a)\1",
        r"[[a]",
    ]
    for pat in patterns:
        rule = "^" + pat
        try:
            compiled = re.compile(rule)
            py_info = (compiled.groups, list(compiled.groupindex.items()))
        except re.error:
            py_info = None

        tpl = f"Value X (a)\n\nStart\n  {rule.replace('$', '$$')}\n"
        if py_info is None:
            with pytest.raises(textfsm.TextFSMTemplateError):
                fsm(tpl)
        else:
            t = fsm(tpl)
            assert t.ParseText("") == []


def test_issue_151_behaviour_switch(monkeypatch):
    """The two #151 tests from google/textfsm pass by default, fail when off."""
    textfsm2.alias_textfsm()
    from upstream_textfsm import textfsm_test  # pylint: disable=import-outside-toplevel

    def run():
        suite = unittest.TestSuite(
            [
                textfsm_test.UnitTestFSM("testAlternationWithoutValueGroup"),
                textfsm_test.UnitTestFSM("testFilldownAlternationWithoutValueGroup"),
            ],
        )
        return unittest.TextTestRunner(stream=io.StringIO()).run(suite)

    monkeypatch.setattr(textfsm.TextFSM, "SKIP_NONPARTICIPATING_GROUPS", True)
    result = run()
    assert result.wasSuccessful(), result.failures
    monkeypatch.setattr(textfsm.TextFSM, "SKIP_NONPARTICIPATING_GROUPS", False)
    assert len(run().failures) == 2


def test_cli(tmp_path):
    tpl = tmp_path / "tpl"
    tpl.write_text(TEMPLATE)
    data = tmp_path / "data"
    data.write_text(TEXT)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        textfsm.parser.main(["textfsm", str(tpl), str(data)])
    assert "FSM Table:\n['Interface', 'Vrf', 'Addr']\n['eth0', 'red'," in out.getvalue()


@pytest.mark.parametrize("pattern", [r"(\B)", r"(x?\B)", r"(a\B)"])
def test_nonword_boundary_matches_cpython(pattern: str) -> None:
    # CPython 3.14 made `\B` match the empty string; older versions do not.
    # textfsm2 must follow the running Python, so empty lines decide here.
    template = f"Value M {pattern}\n\nStart\n  ^${{M}} -> Record\n"
    text = "ab\n\nx\na\n"
    expected = [
        [m.group(1)] for line in text.splitlines() if (m := re.match(pattern, line)) is not None
    ]
    fsm = textfsm.TextFSM(io.StringIO(template))
    assert fsm.ParseText(text) == expected
    if sys.version_info < (3, 14):
        assert fsm._program is not None
        assert {engine for _, engine in fsm._program.engines()} == {"python"}


def test_row_duplicate_and_unhashable_keys():
    row = texttable.Row()
    row.header = ["A", "A", "B"]
    row.values = ["first", "second", "third"]
    assert row["A"] == "second"
    assert row.get("A") == "second"

    unhashable = {"k": 1}
    with pytest.raises(IndexError):
        _ = row[unhashable]
    row2 = texttable.Row()
    with pytest.raises(TypeError):
        row2.header = [unhashable, "ok"]
    row3 = texttable.Row()
    with pytest.raises(TypeError):
        row3[unhashable] = "val1"


def test_inplace_header_mutation_invalidates_caches(tmp_path):
    tbl = texttable.TextTable()
    tbl.header = ["A", "B"]
    tbl.Append(["1", "2"])
    # Mutate header cell in-place (same length; header row has row.table is None).
    tbl[0]["A"] = "X"
    tbl.Append(["3", "4"])
    assert tbl[2].header == ["X", "B"]
    assert tbl[2]["X"] == "3"

    # Append a new header column in-place: NewRow and Append enforce the new width.
    tbl[0]["C"] = "C"
    assert tbl.NewRow().header == ["X", "B", "C"]
    with pytest.raises(TypeError):
        tbl.Append(["5", "6"])
    tbl.Append(["5", "6", "7"])
    assert tbl[3]["C"] == "7"

    idx_file = tmp_path / "index"
    idx_file.write_text("Template, Platform, Command\nt.textfsm, cisco_ios, show version\n")
    idx = clitable.IndexTable(file_path=str(idx_file))
    assert idx.GetRowMatch({"Platform": "cisco_ios", "Command": "show version"}) == 1
    assert idx.compiled is not None
    # Mutate header in-place: fast index must invalidate and fall back cleanly.
    idx.compiled[0]["Command"] = "Cmd"
    assert idx.GetRowMatch({"Platform": "cisco_ios", "Command": "show version"}) == 1
    assert idx._fast_index is None
    assert idx.GetRowMatch({"Platform": "cisco_ios", "Command": "nope"}) == 0


def test_header_list_mutation_bypassing_row_api():
    # The header row's .header/.values lists are public; mutating them directly
    # does not go through Row, so the header cache must check the live values.
    # Expected results are textfsm's (no cache: NewRow iterates the header row).
    tbl = texttable.TextTable()
    tbl.header = ["a", "b"]
    tbl.Append(["1", "2"])
    hdr = tbl.header
    hdr.header.append("c")
    hdr.values.append("C")
    assert tbl.NewRow().header == ["a", "b", "C"]
    with pytest.raises(TypeError, match="Supplied list length != row length"):
        tbl.Append(["x", "y"])
    tbl.Append(["x", "y", "z"])
    assert tbl[2]["C"] == "z"

    hdr.values[0] = "A"  # Same width, renamed in place.
    assert tbl.NewRow().header == ["A", "b", "C"]
    tbl.Append(["p", "q", "r"])
    assert tbl[3]["A"] == "p"

    # A non-str entry equal to the cached name is still a different key.
    class EqualsA:
        def __hash__(self):
            return hash("A")

        def __eq__(self, other):
            return other is self or other == "A"

    key = EqualsA()
    hdr.values[0] = key
    assert tbl.NewRow().header[0] is key


def test_rewrite_readme_urls():
    script = HERE.parent / "scripts" / "rewrite_readme_urls.py"
    if not script.is_file():
        pytest.skip("scripts/rewrite_readme_urls.py not present (e.g. sdist)")
    spec = importlib.util.spec_from_file_location("rewrite_readme_urls", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    sample = (
        "<picture>\n"
        '  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/dark.svg">\n'
        '  <img src="./docs/assets/light.svg" alt="chart">\n'
        '  <img src="https://example.com/keep.svg">\n'
        "</picture>\n"
        "See [contrib](CONTRIBUTING.md), [rel](./docs/guide.md), "
        "[web](https://example.com), [mail](mailto:a@b.c), and [sec](#install).\n"
    )
    out = mod.rewrite_readme(sample, repo="owner/repo", ref="v1.0.0")
    raw = "https://raw.githubusercontent.com/owner/repo/v1.0.0"
    blob = "https://github.com/owner/repo/blob/v1.0.0"
    assert f'srcset="{raw}/docs/assets/dark.svg"' in out
    assert f'src="{raw}/docs/assets/light.svg"' in out
    assert 'src="https://example.com/keep.svg"' in out
    assert f"[contrib]({blob}/CONTRIBUTING.md)" in out
    assert f"[rel]({blob}/docs/guide.md)" in out
    assert "[web](https://example.com)" in out
    assert "[mail](mailto:a@b.c)" in out
    assert "[sec](#install)" in out


def test_extend_by_key_matches_list_values_and_keeps_first_match() -> None:
    """google/textfsm#161: extend() indexes the other table by key.

    List values (as List Values produce) still match by content, the first
    matching row of the other table wins, and rows without a match keep the
    new column's default, as with upstream's former row-by-row scan.
    """
    base = texttable.TextTable()
    base.header = ("Port", "Vlans")
    base.Append(("eth0", ["10", "20"]))
    base.Append(("eth1", ["30"]))
    base.Append(("eth2", []))

    other = texttable.TextTable()
    other.header = ("Port", "Vlans", "Speed")
    other.Append(("eth0", ["10", "20"], "10G"))
    other.Append(("eth0", ["10", "20"], "1G"))  # duplicate key: ignored
    other.Append(("eth1", ["31"], "25G"))  # Vlans differ: no match

    base.extend(other, keys=("Port", "Vlans"))
    assert [row["Speed"] for row in base] == ["10G", "", ""]


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, True), ("", True), ("1", True), ("0", False), ("off", False), ("False", False)],
)
def test_issue_151_default_and_environment(value: str | None, expected: bool) -> None:
    """textfsm2 follows textfsm 2.1.2 for #151 unless the variable turns it off."""
    env = {k: v for k, v in os.environ.items() if k != "TEXTFSM_SKIP_NONPARTICIPATING_GROUPS"}
    if value is not None:
        env["TEXTFSM_SKIP_NONPARTICIPATING_GROUPS"] = value
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "import textfsm2; print(textfsm2.TextFSM.SKIP_NONPARTICIPATING_GROUPS)",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == str(expected)
