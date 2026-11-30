"""Benchmark gate: pass/fail checks on release-build ntc-templates timings.

`scripts/impact.py perf` measures; this script judges. It fails (exit 1) when
a measurement breaks one of the performance goals in AGENTS.md:

- textfsm2 must stay much faster than upstream textfsm (`UPSTREAM_FLOORS`);
- free-threaded Python must be as fast as standard Python (`FT_FLOORS`,
  `--ft-tolerance`);
- a change must not make textfsm2 slower than its base (`--tolerance`).

  # Judge results that already exist (CI does this after `impact.py perf`):
  python scripts/bench/gate.py check .bench/impact/perf.json

  # Measure this tree (and optionally a base ref), then judge:
  python scripts/bench/gate.py run --base main

  # ... and keep the result in scripts/bench/results/ (see its README):
  python scripts/bench/gate.py run --base v0.1.0 --record

Every check is a speed ratio where above 1 means textfsm2 (or the change) is
faster, compared against a floor. Floors sit below what was measured so that
noise between runs does not fail the gate: they guard against regressions;
they are not targets. A workload that needs a lower floor has it in
`FT_FLOORS`, with the measurement behind it.

`--ft-advisory` reports the free-threaded vs standard checks without failing
on them. CI uses it: how much slower 3.15t is than 3.15 depends on the CPU,
and shared runners vary between runs (PR #3, two runs on 2026-11-30: cold
cache 0.934x then 0.908x, warm cache 0.847x then 0.801x), while the vs-base
checks, timed in alternating rounds on one machine, stayed within 3%. A change
that slows free-threading down still fails "vs base (free-threaded)".
"""

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import textwrap
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import impact

ROOT = impact.ROOT
RESULTS = ROOT / "scripts" / "bench" / "results"

# textfsm 2.1.1 time / textfsm2 time, per workload. About half of what was
# measured, because the ratio moves between machines: Apple M1 Pro, CPython
# 3.15.2, ntc-templates 9.4.0, 2026-11 (docs/reference/benchmarks.md):
# cold 8.1x, warm 16.3x, 4 threads about 18x.
UPSTREAM_FLOORS = {
    "ntc_cold": 4.0,
    "ntc_warm": 8.0,
    "ntc_threads": 8.0,
}

# Standard time / free-threaded time. The goal is 1.0 everywhere (AGENTS.md:
# free-threaded as fast as or faster than standard). The floor allows
# --ft-tolerance percent of noise: by default 5% (impact.NOISE_PCT), the same
# margin the PR comment uses; CI passes more for its noisier shared runners.
# Per-workload floors below the default, each with the measurement behind
# it. Remove an entry once the workload is as fast as standard Python again.
# A larger --ft-tolerance can only lower a floor, never raise one.
FT_FLOORS = {
    # The single-threaded Python half of each parse (ntc-templates, CliTable,
    # record handling) runs slower on 3.15t, by how much depends on the CPU:
    # - Apple M1 Pro, CPython 3.15.2, 2026-11: 0.92-0.95x (403 ms standard,
    #   436 ms free-threaded; scripts/bench/results/);
    # - GitHub Actions ubuntu-26.04 x86-64 runner, CPython 3.15.2, 2026-11-30:
    #   0.847x (567.1 ms standard, 669.4 ms free-threaded; PR #3's perf job,
    #   with main at the same 671.8 ms, so not caused by that change).
    # The floor sits about 8% below the lower (CI) measurement, so it also
    # holds on CPUs like the runner's; CI reports it as advisory anyway
    # (--ft-advisory). A change that slows free-threading down is caught by the
    # "vs base (free-threaded)" check.
    "ntc_warm": 0.78,
}

# Base time / head time: a change may be this much slower before it fails.
# Local machines are quieter than shared CI runners; CI passes a larger
# --tolerance (and --ft-tolerance, for the free-threaded checks).
DEFAULT_TOLERANCE_PCT = impact.NOISE_PCT


def _floor(tolerance_pct: float) -> float:
    """The speed ratio that is `tolerance_pct` percent slower than 1."""
    return 1 / (1 + tolerance_pct / 100)


@dataclass
class Check:
    kind: str  # 'upstream', 'free-threaded' or 'regression'
    workload: str
    ratio: float  # above 1: textfsm2 / the change is faster
    floor: float
    note: str = ""
    advisory: bool = False  # reported, but never fails the gate

    @property
    def passed(self) -> bool:
        return self.ratio >= self.floor

    @property
    def failed(self) -> bool:
        """Below its floor and allowed to fail the gate."""
        return not self.passed and not self.advisory


def _ratio(numerator: float | None, denominator: float | None) -> float | None:
    if not numerator or not denominator:
        return None
    return numerator / denominator


def evaluate(
    perf: dict[str, Any],
    *,
    tolerance_pct: float,
    ft_tolerance_pct: float = DEFAULT_TOLERANCE_PCT,
    ft_advisory: bool = False,
) -> list[Check]:
    """Every check the measurements in `perf` (impact.measure_perf) allow.

    `ft_advisory`: free-threaded vs standard checks never fail (see the module
    docstring).
    """
    regression_floor = _floor(tolerance_pct)
    ft_default_floor = _floor(ft_tolerance_pct)
    checks: list[Check] = []
    for wid in impact.NTC_WORKLOADS:
        times = perf["workloads"].get(wid)
        if not times:
            continue
        head = times.get("head")

        ratio = _ratio(times.get("upstream"), head)
        if ratio is not None and wid in UPSTREAM_FLOORS:
            checks.append(Check("upstream", wid, ratio, UPSTREAM_FLOORS[wid]))

        ratio = _ratio(head, times.get("head_ft"))
        if ratio is not None:
            floor = min(FT_FLOORS.get(wid, ft_default_floor), ft_default_floor)
            checks.append(Check("free-threaded", wid, ratio, floor, advisory=ft_advisory))

        for base_key, head_key, note in (
            ("base", "head", "standard"),
            ("base_ft", "head_ft", "free-threaded"),
        ):
            ratio = _ratio(times.get(base_key), times.get(head_key))
            if ratio is not None:
                checks.append(Check("regression", wid, ratio, regression_floor, note=note))
    return checks


def _result(check: Check) -> str:
    if not check.passed:
        return "⚠ below floor (advisory)" if check.advisory else "✗ fail"
    return "✓"


def render(checks: list[Check], perf: dict[str, Any]) -> str:
    """The verdict as a Markdown table."""
    failed = [c for c in checks if c.failed]
    below_advisory = [c for c in checks if not c.passed and c.advisory]
    # 3.15.2 -> 3.15: both builds report the same version number.
    minor = ".".join(str(perf.get("python_version", "")).split(".")[:2])
    labels = {
        "upstream": f"vs `{perf.get('upstream_spec') or 'textfsm'}`",
        "free-threaded": f"{minor}t vs {minor}" if minor else "free-threaded",
        "regression": "vs base",
    }
    verdict = "passed" if not failed else f"failed ({len(failed)} checks)"
    lines = [
        f"### Benchmark gate: {verdict}",
        "",
        *textwrap.wrap(
            "Speed ratios, above 1× is faster. Floors guard against regressions; "
            "`scripts/bench/gate.py` explains each one.",
            width=80,
        ),
        "",
        "| Check | Workload | Ratio | Floor | Result |",
        "|---|---|---:|---:|---|",
    ]
    for c in checks:
        label = labels[c.kind] + (f" ({c.note})" if c.note else "")
        lines.append(
            f"| {label} | {impact.NTC_WORKLOADS[c.workload]} "
            f"| {c.ratio:.2f}× | {c.floor:.2f}× | {_result(c)} |"
        )
    if any(c.advisory for c in checks):
        lines += [
            "",
            *textwrap.wrap(
                "Free-threaded vs standard checks are advisory here: the ratio "
                "depends on the runner's CPU. "
                + (
                    f"{len(below_advisory)} below its floor; compare on one machine "
                    "with `make gate`."
                    if below_advisory
                    else "All within their floors."
                ),
                width=80,
            ),
        ]
    if not checks:
        lines += ["", "No measurements to judge."]
    return "\n".join(lines) + "\n"


def machine_slug() -> str:
    """CPU and OS, e.g. `apple-m1-pro-darwin`: names a machine in result files
    without the host name (which can be personal)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import update_docs

    cpu = re.sub(r"\((r|tm)\)|cpu|@.*$", "", update_docs._detect_cpu().lower())
    slug = re.sub(r"[^a-z0-9]+", "-", f"{cpu} {platform.system().lower()}")
    return slug.strip("-")


def record(
    perf: dict[str, Any],
    checks: list[Check],
    *,
    label: str,
    base_label: str | None,
    machine: str,
) -> Path:
    """Write the measurements and the verdict to scripts/bench/results/."""
    date = datetime.now(UTC).date().isoformat()
    # Recorded so that a run on a busy machine is recognisable later.
    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else None
    cpus = os.cpu_count()
    stem = f"{date}-{label}-py{perf['python_version']}-{machine}"
    RESULTS.mkdir(parents=True, exist_ok=True)
    data = {
        "label": label,
        "base_label": base_label,
        "machine": machine,
        "date": date,
        "load_average": load,
        "cpus": cpus,
        "perf": perf,
        "checks": [
            {
                **asdict(c),
                "passed": c.passed,
                "failed": c.failed,
            }
            for c in checks
        ],
    }
    json_path = RESULTS / f"{stem}.json"
    json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tables = impact.render(
        head_cov=None,
        base_cov=None,
        perf=perf,
        base_label=base_label or "base",
        head_label=label,
        heading="#",
    )
    intro = (
        f"{date}, measured by `scripts/bench/gate.py`. Compare only with results "
        "from the same machine."
    )
    if load is not None:
        intro += f" Load average {load:.1f} on {cpus} CPUs."
    md = (
        f"# {label} on {machine}\n\n"
        f"{textwrap.fill(intro, width=80)}\n\n"
        f"{tables}\n{render(checks, perf).replace('### ', '## ', 1)}"
    )
    md_path = RESULTS / f"{stem}.md"
    md_path.write_text(md, encoding="utf-8")
    print(f"wrote {json_path.relative_to(ROOT)} and .md", file=sys.stderr)
    return json_path


def report(checks: list[Check], perf: dict[str, Any]) -> bool:
    """Print the verdict (and add it to the GitHub job summary); True if passed."""
    text = render(checks, perf)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as f:
            f.write(text)
    return not any(c.failed for c in checks)


def _measure(base_ref: str | None, *, rounds: int, upstream: str | None) -> dict:
    base_tree = impact.WORK / "gate-base"
    if base_ref:
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(base_tree)],
            cwd=ROOT,
            capture_output=True,
            check=False,
        )
        subprocess.run(
            ["git", "worktree", "add", "--detach", str(base_tree), base_ref],
            cwd=ROOT,
            check=True,
        )
    try:
        return impact.measure_perf(
            base_src=base_tree if base_ref else None,
            head_src=ROOT,
            upstream_spec=upstream,
            rounds=rounds,
        )
    finally:
        if base_ref:
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(base_tree)],
                cwd=ROOT,
                check=False,
            )


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument(
        "--tolerance",
        type=float,
        default=DEFAULT_TOLERANCE_PCT,
        help="percent slower than the base before a regression check fails",
    )
    ap.add_argument(
        "--ft-tolerance",
        type=float,
        default=DEFAULT_TOLERANCE_PCT,
        help="percent slower than standard Python before a free-threaded check "
        "fails (FT_FLOORS entries keep their lower floors)",
    )
    ap.add_argument(
        "--ft-advisory",
        action="store_true",
        help="report the free-threaded vs standard checks without failing on "
        "them (CI: shared runners vary between runs)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="judge an impact.py perf JSON file or a recorded result")
    c.add_argument("perf", type=Path)
    r = sub.add_parser("run", help="measure release builds, then judge")
    r.add_argument("--base", help="git ref to compare against (optional)")
    r.add_argument("--rounds", type=int, default=5)
    r.add_argument("--upstream", default="textfsm==2.1.1", help='"" to skip')
    r.add_argument(
        "--record",
        action="store_true",
        help="also write the result to scripts/bench/results/",
    )
    r.add_argument("--label", help="name of this tree in the record")
    r.add_argument("--machine", help="machine name (default: CPU and OS)")
    args = ap.parse_args(argv)

    if args.cmd == "check":
        perf = json.loads(args.perf.read_text(encoding="utf-8"))
        # A record from scripts/bench/results/ holds the measurements under 'perf'.
        perf = perf.get("perf", perf)
    else:
        perf = _measure(args.base, rounds=args.rounds, upstream=args.upstream or None)
    checks = evaluate(
        perf,
        tolerance_pct=args.tolerance,
        ft_tolerance_pct=args.ft_tolerance,
        ft_advisory=args.ft_advisory,
    )
    passed = report(checks, perf)
    if args.cmd == "run" and args.record:
        record(
            perf,
            checks,
            label=args.label or perf["revs"]["head"] or "head",
            base_label=args.base,
            machine=args.machine or machine_slug(),
        )
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
