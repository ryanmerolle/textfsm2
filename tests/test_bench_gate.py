"""scripts/bench/gate.py judges measurements as its floors say."""

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if not (SCRIPTS / "bench" / "gate.py").is_file():  # not in the sdist
    pytest.skip("needs scripts/ (a git checkout)", allow_module_level=True)
sys.path.insert(0, str(SCRIPTS))
_spec = importlib.util.spec_from_file_location("bench_gate", SCRIPTS / "bench" / "gate.py")
assert _spec is not None and _spec.loader is not None
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)


def perf(**workloads: dict[str, float]) -> dict:
    return {
        "python_version": "3.15.2",
        "ft_python_version": "3.15.2",
        "upstream_spec": "textfsm==2.1.1",
        "workloads": workloads,
    }


def kinds(checks: list, *, passed: bool) -> set[tuple[str, str]]:
    return {(c.kind, c.workload) for c in checks if c.passed is passed}


def test_healthy_measurements_pass() -> None:
    checks = gate.evaluate(
        perf(
            ntc_cold={"upstream": 6.6, "head": 0.8, "head_ft": 0.79, "base": 0.81},
            ntc_threads={"upstream": 6.9, "head": 0.37, "head_ft": 0.18},
        ),
        tolerance_pct=5,
    )
    assert kinds(checks, passed=False) == set()
    assert ("regression", "ntc_cold") in kinds(checks, passed=True)
    # No base for ntc_threads: no regression check rather than a failure.
    assert ("regression", "ntc_threads") not in kinds(checks, passed=True)


@pytest.mark.parametrize(
    ("times", "failing"),
    [
        # Only 3x faster than textfsm: below the 4x floor.
        ({"upstream": 3.0, "head": 1.0}, ("upstream", "ntc_cold")),
        # Free-threaded 10% slower than standard.
        ({"head": 1.0, "head_ft": 1.1}, ("free-threaded", "ntc_cold")),
        # 10% slower than the base with a 5% tolerance.
        ({"head": 1.1, "base": 1.0}, ("regression", "ntc_cold")),
    ],
)
def test_each_goal_can_fail(times: dict, failing: tuple[str, str]) -> None:
    checks = gate.evaluate(perf(ntc_cold=times), tolerance_pct=5)
    assert kinds(checks, passed=False) == {failing}


def test_workload_floor_from_ft_floors() -> None:
    # ntc_warm: free-threaded 0.92x passes its FT_FLOORS floor, though it is
    # below the default floor for other workloads.
    checks = gate.evaluate(perf(ntc_warm={"head": 0.403, "head_ft": 0.436}), tolerance_pct=5)
    (check,) = checks
    assert check.passed
    assert check.floor == gate.FT_FLOORS["ntc_warm"]


def test_ft_tolerance_is_configurable() -> None:
    # Free-threaded 8% slower: fails at the default 5%, passes at 10% (CI).
    times = {"head": 1.0, "head_ft": 1.08}
    assert not gate.evaluate(perf(ntc_cold=times), tolerance_pct=5)[0].passed
    checks = gate.evaluate(perf(ntc_cold=times), tolerance_pct=5, ft_tolerance_pct=10)
    assert checks[0].passed
    # An FT_FLOORS workload keeps its own, lower floor.
    (warm,) = gate.evaluate(
        perf(ntc_warm={"head": 1.0, "head_ft": 1.1}),
        tolerance_pct=5,
        ft_tolerance_pct=10,
    )
    assert warm.floor == gate.FT_FLOORS["ntc_warm"]


def test_ft_advisory_reports_but_never_fails() -> None:
    # Free-threaded 15% slower than standard: fails normally, advisory in CI.
    measured = perf(ntc_cold={"head": 1.0, "head_ft": 1.15, "base_ft": 1.15})
    strict = gate.evaluate(measured, tolerance_pct=10)
    assert [c.kind for c in strict if c.failed] == ["free-threaded"]
    advisory = gate.evaluate(measured, tolerance_pct=10, ft_advisory=True)
    assert not any(c.failed for c in advisory)
    text = gate.render(advisory, measured)
    assert "Benchmark gate: passed" in text
    assert "⚠ below floor (advisory)" in text
    # A change that slows free-threading down still fails, advisory or not.
    slower = perf(ntc_cold={"head": 1.0, "head_ft": 1.3, "base_ft": 1.15})
    failed = gate.evaluate(slower, tolerance_pct=10, ft_advisory=True)
    assert [(c.kind, c.note) for c in failed if c.failed] == [("regression", "free-threaded")]


def test_tolerance_is_configurable() -> None:
    times = {"head": 1.08, "base": 1.0}
    assert not gate.evaluate(perf(ntc_cold=times), tolerance_pct=5)[0].passed
    assert gate.evaluate(perf(ntc_cold=times), tolerance_pct=10)[0].passed


def test_pr_comment_when_measurements_were_skipped() -> None:
    import impact

    text = impact.render_pr_comment(head_cov=None, base_cov=None, perf=None, skipped=True)
    assert text.startswith(impact.COMMENT_MARKER)
    assert "Not measured" in text
