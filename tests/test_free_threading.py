"""Free-threaded Python support: the GIL stays off and threads agree.

textfsm2 aims to run on free-threaded CPython (3.14t, 3.15t) without
re-enabling the GIL and with results identical to a sequential run. These
tests run on every build; the GIL check only means something on a
free-threaded one. CI also runs the whole suite there under
`pytest -p gilguard`, which fails on any import that turns the GIL back on.
"""

import importlib.metadata
import io
import sys
import sysconfig
import threading
from pathlib import Path

import pytest
import textfsm2

ROOT = Path(__file__).resolve().parents[1]
NTC = ROOT / "reference" / "ntc-templates"
FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))

TEMPLATE = """\
Value Required INTERFACE (\\S+)
Value STATUS (up|down)
Value List ADDRESSES (\\d+\\.\\d+\\.\\d+\\.\\d+)

Start
  ^${INTERFACE} is ${STATUS} -> Continue
  ^\\s+inet ${ADDRESSES}
  ^\\S+ is -> Record
"""


def _text(n: int) -> str:
    lines = []
    for i in range(n):
        lines.append(f"eth{i} is {'up' if i % 3 else 'down'}")
        lines.extend(f"  inet 10.{i % 250}.{j}.1" for j in range(i % 4))
    lines.append("end is down")
    return "\n".join(lines) + "\n"


def _run_threads(fn, count: int) -> list:
    results = [None] * count
    errors = []
    start = threading.Barrier(count)

    def Work(idx: int) -> None:
        try:
            start.wait()
            results[idx] = fn(idx)
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            errors.append(exc)

    workers = [threading.Thread(target=Work, args=(i,)) for i in range(count)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    if errors:
        raise errors[0]
    return results


@pytest.mark.skipif(not FREE_THREADED, reason="needs a free-threaded build")
def test_gil_stays_disabled():
    import textfsm2._core

    textfsm2.alias_textfsm()
    textfsm2.TextFSM(io.StringIO(TEMPLATE)).ParseText(_text(5))
    assert not sys._is_gil_enabled()  # ty: ignore[missing-attribute]  # 3.13+


def test_threads_match_sequential_parse():
    """Many threads share the template cache and parse concurrently."""
    texts = [_text(n) for n in range(1, 41)]
    expected = [textfsm2.TextFSM(io.StringIO(TEMPLATE)).ParseText(t) for t in texts]

    def Parse(idx: int) -> list:
        out = []
        for _ in range(5):
            for text in texts[idx % 4 :: 4]:
                out.append(textfsm2.TextFSM(io.StringIO(TEMPLATE)).ParseText(text))
        return out

    for idx, got in enumerate(_run_threads(Parse, 8)):
        want = list(expected[idx % 4 :: 4]) * 5
        assert got == want


def _ntc_installed() -> bool:
    try:
        importlib.metadata.version("ntc_templates")
    except importlib.metadata.PackageNotFoundError:
        return False
    return (NTC / "pyproject.toml").is_file()


@pytest.mark.skipif(
    not _ntc_installed(),
    reason="ntc-templates not checked out and installed (make refs)",
)
def test_threads_match_sequential_ntc_templates():
    """ntc-templates parse_output from 8 threads equals a sequential run."""
    textfsm2.alias_textfsm()
    from ntc_templates.parse import parse_output

    cases = []
    # Sorted as strings, as before pathlib, so cases[::4] picks the same files.
    for raw in sorted((NTC / "tests").glob("*/*/*.raw"), key=str):
        plat, command = raw.relative_to(NTC / "tests").parts[:2]
        cases.append((plat, " ".join(command.split("_")), raw.read_text(encoding="utf-8")))
    cases = cases[::4]  # a quarter of the corpus keeps this test quick

    expected = [parse_output(platform=p, command=c, data=d) for p, c, d in cases]

    def Parse(idx: int) -> dict:
        return {
            j: parse_output(platform=p, command=c, data=d)
            for j, (p, c, d) in enumerate(cases)
            if j % 8 == idx
        }

    merged = {}
    for part in _run_threads(Parse, 8):
        merged.update(part)
    assert [merged[j] for j in range(len(cases))] == expected


def test_concurrent_materialize_keeps_native_path():
    """Concurrent lazy attribute reads build one model and keep the native path."""
    attrs = ("values", "states", "state_list", "value_map", "_cur_state")
    sample = _text(3)
    expected = textfsm2.TextFSM(io.StringIO(TEMPLATE)).ParseText(sample)

    def ReadAttrs(fsm: textfsm2.TextFSM, idx: int) -> dict[str, object]:
        offset = idx % len(attrs)
        rotated = attrs[offset:] + attrs[:offset]
        return {name: getattr(fsm, name) for name in rotated}

    for _ in range(20):
        fsm = textfsm2.TextFSM(io.StringIO(TEMPLATE))

        def Read(idx: int, target: textfsm2.TextFSM = fsm) -> dict[str, object]:
            return ReadAttrs(target, idx)

        results = _run_threads(Read, 8)
        first = results[0]
        assert all(got[name] is first[name] for got in results for name in attrs)
        assert fsm._lazy is None
        assert fsm._NativeStateIndex() == 0
        assert fsm.ParseText(sample) == expected
