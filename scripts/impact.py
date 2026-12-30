"""Measure the impact of a change: test coverage and ntc-templates speed.

Compares two source trees (a PR against its base, or a release against the
previous release) and renders the result as Markdown. CI posts it as a PR
comment; `scripts/release.py` writes it into CHANGELOG.md.

  # Line coverage of the Python package and the Rust core (needs
  # cargo-llvm-cov and llvm-tools; Rust coverage is skipped without them).
  python scripts/impact.py coverage --src . --out head-cov.json

  # ntc-templates `parse_output`, release builds, interleaved rounds, on the
  # standard interpreter and its free-threaded build (3.15 and 3.15t).
  python scripts/impact.py perf --base-src ../base --head-src . --out perf.json

  python scripts/impact.py report --head-cov head-cov.json \\
    --base-cov base-cov.json --perf perf.json --out impact.md

Needs the ntc-templates submodule (`make refs`) for `perf`. Builds go to
`.bench/impact/`; never benchmark the editable dev build.
"""

import argparse
import json
import os
import platform
import shlex
import shutil
import statistics
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".bench" / "impact"
WORKLOAD = ROOT / "scripts" / "bench" / "workload.py"
NTC = ROOT / "reference" / "ntc-templates"
# An uninitialised submodule is an empty directory: look for real content.
NTC_READY = (NTC / "pyproject.toml").is_file()
COMMENT_MARKER = "<!-- textfsm2-impact -->"
# Relative timing changes smaller than this are within shared-runner noise.
NOISE_PCT = 5.0
NTC_WORKLOADS = {
    "ntc_cold": "cold cache",
    "ntc_warm": "warm cache",
    "ntc_threads": "warm cache, 4 threads",
}


def _run(
    cmd: list[str],
    *,
    cwd: Path = ROOT,
    env: dict[str, str] | None = None,
    capture: bool = False,
) -> str:
    print("+", shlex.join(cmd), file=sys.stderr)
    res = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        check=True,
    )
    return res.stdout or ""


def _tool(name: str) -> str:
    for candidate in (
        ROOT / ".venv" / "bin" / name,
        Path(sys.executable).parent / name,
    ):
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if not found:
        msg = f'{name} not found: run "uv sync"'
        raise FileNotFoundError(msg)
    return found


def _venv_python(venv: Path) -> Path:
    win = venv / "Scripts" / "python.exe"
    return win if win.exists() else venv / "bin" / "python"


def _git_rev(src: Path) -> str:
    res = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=src,
        text=True,
        capture_output=True,
        check=False,
    )
    return res.stdout.strip() if res.returncode == 0 else ""


def _fresh_venv(name: str, spec: str | None = None) -> Path:
    venv = WORK / f"venv-{name}"
    if venv.exists():
        shutil.rmtree(venv)
    _run([_tool("uv"), "venv", "-q", "-p", spec or _python_spec(), str(venv)])
    return venv


def _python_version() -> str:
    pv = ROOT / ".python-version"
    if pv.is_file() and pv.read_text(encoding="utf-8").strip():
        return pv.read_text(encoding="utf-8").strip().removesuffix("t")
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def _python_spec() -> str:
    """The standard (GIL) build of the project's Python, e.g. 3.15+gil.

    A bare `3.15` may resolve to an installed free-threaded 3.15t.
    """
    return f"{_python_version()}+gil"


def _ft_spec() -> str:
    """The free-threaded build of the project's Python, e.g. 3.15t."""
    return f"{_python_version()}t"


def _pip_install(venv: Path, *args: str) -> None:
    _run(
        [
            _tool("uv"),
            "pip",
            "install",
            "-q",
            "--python",
            str(_venv_python(venv)),
            *args,
        ]
    )


def _build_wheel(
    src: Path,
    name: str,
    *,
    release: bool,
    env: dict[str, str] | None = None,
    interpreter: Path | None = None,
) -> Path:
    out = WORK / "wheels" / name
    if out.exists():
        shutil.rmtree(out)
    cmd = [_tool("maturin"), "build", "-q", "-o", str(out)]
    if release:
        cmd.append("--release")
    if interpreter is not None:
        # The abi3 wheel serves standard builds; a free-threaded interpreter
        # gets a version-specific wheel (cp315t).
        cmd += ["-i", str(interpreter)]
    _run(cmd, cwd=src, env=env)
    wheels = sorted(out.glob("*.whl"))
    if not wheels:
        msg = f"maturin produced no wheel in {out}"
        raise FileNotFoundError(msg)
    return wheels[0]


# Coverage ------------------------------------------------------------------


def _llvm_cov_env(src: Path) -> dict[str, str] | None:
    """Environment that instruments Rust builds, or None without llvm-cov."""
    try:
        out = _run(
            ["cargo", "llvm-cov", "show-env", "--sh"],
            cwd=src,
            capture=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        print(
            "warning: cargo-llvm-cov or llvm-tools unavailable; skipping Rust "
            "coverage (install with `cargo install cargo-llvm-cov` and "
            "`rustup component add llvm-tools`)",
            file=sys.stderr,
        )
        return None
    env = dict(os.environ)
    for line in out.splitlines():
        match shlex.split(line):
            case ["export", assignment] if "=" in assignment:
                key, _, value = assignment.partition("=")
                env[key] = value
    return env


def _rust_test_env(env: dict[str, str]) -> dict[str, str]:
    """`env` for `cargo test`, whose binary links libpython.

    PyO3 links the test binary against the `python3` it finds first; pin it to
    the interpreter running this script. A uv-managed Python keeps its shared
    libpython in its own lib/ directory, outside the loader's search path on
    Linux, so add that directory (macOS records the full path instead).
    """
    env = dict(env)
    env["PYO3_PYTHON"] = sys.executable
    if sys.platform.startswith("linux"):
        libdir = str(Path(sys.base_prefix) / "lib")
        env["LD_LIBRARY_PATH"] = os.pathsep.join(
            p for p in (libdir, env.get("LD_LIBRARY_PATH")) if p
        )
    return env


def _test_requirements() -> Path:
    reqs = WORK / "test-requirements.txt"
    reqs.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            _tool("uv"),
            "export",
            "-q",
            "--frozen",
            "--only-group",
            "test",
            "--no-hashes",
            "--no-emit-project",
            "-o",
            str(reqs),
        ]
    )
    return reqs


def measure_coverage(src: Path, name: str) -> dict[str, Any]:
    """Line coverage of `src`'s test suite over its Python and Rust code.

    The wheel is installed into a throwaway venv (never the editable dev
    install), and the tests run against it, as the release workflow does.
    """
    src = src.resolve()
    cov_env = _llvm_cov_env(src)
    build_env = cov_env or dict(os.environ)
    if cov_env is not None:
        _run(["cargo", "llvm-cov", "clean", "--workspace"], cwd=src, env=cov_env)

    venv = _fresh_venv(f"cov-{name}")
    _pip_install(venv, "-r", str(_test_requirements()))
    if NTC_READY:
        _pip_install(venv, "--no-deps", "-e", str(NTC))
    _pip_install(
        venv,
        "--no-deps",
        str(_build_wheel(src, f"cov-{name}", release=False, env=build_env)),
    )

    py = str(_venv_python(venv))
    data = WORK / f"coverage-{name}.data"
    report = WORK / f"coverage-{name}.json"
    test_env = dict(build_env)
    test_env["COVERAGE_FILE"] = str(data)
    # Tests that need ntc-templates look for it in the source tree; give another
    # tree (a base worktree) the same checkout so both measure the same tests.
    # (A worktree has an empty directory where the submodule would be.) Link it
    # where this layout keeps it and where revisions before the move to
    # reference/ did, so a base from either layout finds it.
    if NTC_READY and src != ROOT:
        for ntc_link in (src / NTC.relative_to(ROOT), src / "ntc-templates"):
            ntc_link.parent.mkdir(parents=True, exist_ok=True)
            if ntc_link.is_dir() and not ntc_link.is_symlink() and not any(ntc_link.iterdir()):
                ntc_link.rmdir()
            if not ntc_link.exists():
                ntc_link.symlink_to(NTC, target_is_directory=True)
    # `python/` is not on sys.path (the source root has no `textfsm2/`), so
    # the tests import the installed, instrumented wheel.
    _run(
        [
            py,
            "-m",
            "coverage",
            "run",
            "--source=textfsm2",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "tests",
        ],
        cwd=src,
        env=test_env,
    )
    _run([py, "-m", "coverage", "json", "-q", "-o", str(report)], env=test_env)
    totals = json.loads(report.read_text(encoding="utf-8"))["totals"]
    result: dict[str, Any] = {
        "rev": _git_rev(src),
        "python": {
            "covered": totals["covered_lines"],
            "total": totals["num_statements"],
            "pct": totals["percent_covered"],
        },
        "rust": None,
    }

    if cov_env is not None:
        _run(["cargo", "test", "--lib", "-q"], cwd=src, env=_rust_test_env(cov_env))
        rust_json = WORK / f"llvm-cov-{name}.json"
        _run(
            [
                "cargo",
                "llvm-cov",
                "report",
                "--json",
                "--summary-only",
                "--output-path",
                str(rust_json),
            ],
            cwd=src,
            env=cov_env,
        )
        lines = json.loads(rust_json.read_text(encoding="utf-8"))["data"][0]["totals"]["lines"]
        result["rust"] = {
            "covered": lines["covered"],
            "total": lines["count"],
            "pct": lines["percent"],
        }
    return result


# Performance ---------------------------------------------------------------


def _perf_venv(
    name: str,
    *,
    spec: str | None = None,
    src: Path | None = None,
    pip: str | None = None,
    env: dict[str, str] | None = None,
) -> Path:
    """A venv with ntc-templates and either a release build of `src` or `pip`."""
    venv = _fresh_venv(f"perf-{name}", spec)
    _pip_install(venv, "--no-deps", "-e", str(NTC))
    if src is not None:
        wheel = _build_wheel(
            src.resolve(),
            name,
            release=True,
            env=env,
            interpreter=_venv_python(venv),
        )
        _pip_install(venv, "--no-deps", str(wheel))
    if pip:
        _pip_install(venv, pip)
    return venv


def _measure_once(venv: Path, workload: str) -> dict[str, Any]:
    env = dict(os.environ)
    if workload == "ntc_warm":
        env["TEXTFSM_CACHE_SIZE"] = "2048"
    out = _run(
        [
            str(_venv_python(venv)),
            "-P",
            str(WORKLOAD),
            "measure",
            "--only",
            workload,
        ],
        env=env,
        capture=True,
    )
    return json.loads(out)


def warn_if_busy() -> None:
    """Benchmarks on a loaded machine are noise; say so loudly."""
    if not hasattr(os, "getloadavg"):
        return
    load = os.getloadavg()[0]
    cpus = os.cpu_count() or 1
    if load > cpus / 2:
        print(
            f"\nwarning: load average {load:.1f} on {cpus} CPUs; other work will "
            "skew the timings. Close other programs for release numbers.\n",
            file=sys.stderr,
        )


def _build_perf_venvs(
    *,
    base_src: Path | None,
    head_src: Path,
    upstream_spec: str | None,
    free_threaded: bool,
    ft: str,
    env: dict[str, str],
) -> dict[str, Path]:
    venvs: dict[str, Path] = {"head": _perf_venv("head", src=head_src, env=env)}
    if base_src is not None:
        venvs["base"] = _perf_venv("base", src=base_src, env=env)
    if free_threaded:
        venvs["head_ft"] = _perf_venv("head-ft", spec=ft, src=head_src, env=env)
        if base_src is not None:
            venvs["base_ft"] = _perf_venv("base-ft", spec=ft, src=base_src, env=env)
    if upstream_spec:
        venvs["upstream"] = _perf_venv("upstream", pip=upstream_spec)
    return venvs


def _run_perf_rounds(
    venvs: dict[str, Path],
    rounds: int,
    ft: str,
) -> tuple[
    dict[str, dict[str, list[float]]],
    dict[str, dict[str, list[float]]],
    dict[str, dict[str, list[float]]],
    dict[str, dict[str, Any]],
]:
    samples: dict[str, dict[str, list[float]]] = {
        w: {impl: [] for impl in venvs} for w in NTC_WORKLOADS
    }
    cpu: dict[str, dict[str, list[float]]] = {
        w: {impl: [] for impl in venvs} for w in NTC_WORKLOADS
    }
    rss: dict[str, dict[str, list[float]]] = {
        w: {impl: [] for impl in venvs} for w in NTC_WORKLOADS
    }
    info: dict[str, dict[str, Any]] = {}
    # Upstream textfsm is ~10x slower and only gives context: one round.
    for i in range(rounds):
        order = [impl for impl in venvs if impl != "upstream" or i == 0]
        if i % 2:
            order.reverse()
        for workload in NTC_WORKLOADS:
            for impl in order:
                data = _measure_once(venvs[impl], workload)
                if impl.endswith("_ft") and data.get("gil_enabled", True):
                    msg = f"{impl}: the GIL is enabled on {ft}; something re-enabled it"
                    raise RuntimeError(msg)
                info.setdefault(impl, data)
                result = data["workloads"][workload]
                samples[workload][impl].append(float(result["median_s"]))
                if result.get("cpu_s") is not None:
                    cpu[workload][impl].append(float(result["cpu_s"]))
                if data.get("peak_rss_bytes"):
                    rss[workload][impl].append(float(data["peak_rss_bytes"]))
    return samples, cpu, rss, info


def measure_perf(
    *,
    base_src: Path | None,
    head_src: Path,
    upstream_spec: str | None,
    rounds: int,
    free_threaded: bool = True,
) -> dict[str, Any]:
    """Median ntc-templates timings of release builds, interleaved.

    Builds head (and base) for the standard interpreter and, with
    `free_threaded`, for its free-threaded build (3.15 and 3.15t).
    """
    if not NTC_READY:
        msg = f"needs the ntc-templates submodule at {NTC} (run `make refs`)"
        raise FileNotFoundError(msg)
    warn_if_busy()
    # One target dir for every release build, so dependencies compile once.
    env = dict(os.environ)
    env["CARGO_TARGET_DIR"] = str(WORK / "target-release")

    ft = _ft_spec()
    venvs = _build_perf_venvs(
        base_src=base_src,
        head_src=head_src,
        upstream_spec=upstream_spec,
        free_threaded=free_threaded,
        ft=ft,
        env=env,
    )
    samples, cpu, rss, info = _run_perf_rounds(venvs, rounds, ft)

    return {
        "python_version": info["head"]["python_version"],
        "ft_python_version": (info["head_ft"]["python_version"] if free_threaded else None),
        "machine": f"{platform.system()} {platform.machine()}",
        "rounds": rounds,
        "ntc_files": int(info["head"]["ntc_files"]),
        # Every build is measured against the same (head's) checkout.
        "ntc_templates": info["head"].get("ntc_templates"),
        "upstream_spec": upstream_spec,
        "revs": {
            "head": _git_rev(head_src),
            "base": _git_rev(base_src) if base_src is not None else None,
        },
        "workloads": {
            # Best of the rounds (each a per-process median), as timeit does:
            # background load only ever makes a run slower.
            w: {impl: min(vals) for impl, vals in by_impl.items()}
            for w, by_impl in samples.items()
        },
        # CPU time (all threads) and peak RSS of each workload's process. CPU:
        # best of the rounds, like the timings; memory: the median.
        "resources": {
            w: {
                impl: {
                    "cpu_s": min(cpu[w][impl]) if cpu[w][impl] else None,
                    "peak_rss_bytes": (statistics.median(rss[w][impl]) if rss[w][impl] else None),
                }
                for impl in venvs
            }
            for w in NTC_WORKLOADS
        },
    }


# Rendering -----------------------------------------------------------------


def _fmt_s(seconds: float) -> str:
    return f"{seconds * 1000:.0f} ms" if seconds < 1 else f"{seconds:.2f} s"


def _fmt_pct(cov: dict[str, Any] | None) -> str:
    return "—" if cov is None else f"{cov['pct']:.1f}%"


# Coverage changes smaller than this round to 0.0 percentage points.
_PP_ZERO = 0.05


def _fmt_pp(base: dict[str, Any] | None, head: dict[str, Any] | None) -> str:
    if base is None or head is None:
        return "—"
    delta = head["pct"] - base["pct"]
    if abs(delta) < _PP_ZERO:
        return "±0.0 pp"
    return f"{delta:+.1f} pp"


def _fmt_change(base_s: float, head_s: float) -> str:
    pct = (head_s / base_s - 1.0) * 100.0
    if abs(pct) < NOISE_PCT:
        return f"{pct:+.1f}% (noise)"
    return f"{pct:+.1f}% ({'slower' if pct > 0 else 'faster'})"


def render(
    *,
    head_cov: dict[str, Any] | None,
    base_cov: dict[str, Any] | None,
    perf: dict[str, Any] | None,
    base_label: str,
    head_label: str,
    heading: str = "##",
) -> str:
    """Markdown tables for coverage and performance (either may be missing)."""
    out: list[str] = []
    if head_cov is not None:
        if base_cov is not None:
            header = f"| Lines covered | {base_label} | {head_label} | Change |"
            align = "|---|---:|---:|---:|"
        else:
            header = f"| Lines covered | {head_label} |"
            align = "|---|---:|"
        out += [f"{heading}# Coverage", "", header, align]
        for key, label in (
            ("python", "Python (`textfsm2`)"),
            ("rust", "Rust (`_core`)"),
        ):
            head = head_cov.get(key)
            if base_cov is None:
                if head is not None:
                    out.append(f"| {label} | {_fmt_pct(head)} |")
                continue
            base = base_cov.get(key)
            if base is None and head is None:
                continue
            out.append(f"| {label} | {_fmt_pct(base)} | {_fmt_pct(head)} | {_fmt_pp(base, head)} |")
        out.append("")

    if perf is not None:
        out += _render_perf(perf, base_label, head_label, heading)
    return "\n".join(out).rstrip() + "\n"


def _ntc_label(ref: dict[str, str] | None) -> str:
    """E.g. `ntc-templates 9.4.0 (06fa333, 2026-11-19)`."""
    sys.path.insert(0, str(WORKLOAD.parent))
    import workload

    return workload.ntc_templates_label(ref)


def _fmt_ft(std_s: float, ft_s: float) -> str:
    """Free-threaded speed relative to standard; ✓ when same or better."""
    speedup = std_s / ft_s
    ok = ft_s <= std_s * (1 + NOISE_PCT / 100)
    return f"{speedup:.2f}× {'✓' if ok else '✗'}"


def _render_perf(
    perf: dict[str, Any],
    base_label: str,
    head_label: str,
    heading: str,
) -> list[str]:
    files = int(perf["ntc_files"])
    wids = [w for w in NTC_WORKLOADS if w in perf["workloads"]]
    first = perf["workloads"][wids[0]]
    has_base = "base" in first
    has_up = "upstream" in first
    std = perf["python_version"]

    cols = ["ntc-templates `parse_output`"]
    if has_base:
        cols.append(base_label)
    cols.append(head_label)
    if has_base:
        cols.append("Change")
    if has_up:
        cols.append(f"vs `{perf['upstream_spec']}`")
    out = [
        f"{heading}# Performance",
        "",
        *textwrap.wrap(
            f"Release builds parsing all {files:,} test files of "
            f"{_ntc_label(perf.get('ntc_templates'))} on Python {std}.",
            width=80,
        ),
        "",
        "| " + " | ".join(cols) + " |",
        "|---|" + "---:|" * (len(cols) - 1),
    ]
    for wid in wids:
        times = perf["workloads"][wid]
        row = [NTC_WORKLOADS[wid]]
        if has_base:
            row.append(_fmt_s(times["base"]))
        row.append(_fmt_s(times["head"]))
        if has_base:
            row.append(_fmt_change(times["base"], times["head"]))
        if has_up:
            row.append(
                f"{times['upstream'] / times['head']:.1f}× faster" if "upstream" in times else "—"
            )
        out.append("| " + " | ".join(row) + " |")

    if "head_ft" in first:
        out += _render_ft(perf, wids, base_label, head_label, heading)

    if perf.get("resources"):
        out += _render_resources(perf, base_label, head_label, heading)

    note = (
        f"Best of {perf['rounds']} interleaved rounds on {perf['machine']}. "
        f"Changes under ±{NOISE_PCT:.0f}% are usually noise."
    )
    return [*out, "", *textwrap.wrap(note, width=80), ""]


def _render_ft(
    perf: dict[str, Any],
    wids: list[str],
    base_label: str,
    head_label: str,
    heading: str,
) -> list[str]:
    """The free-threaded Python table of the performance section."""
    has_base = "base" in perf["workloads"][wids[0]]
    std = perf["python_version"]
    out: list[str] = []
    ft = perf["ft_python_version"]
    std_short = ".".join(std.split(".")[:2])
    cols = ["ntc-templates `parse_output`"]
    if has_base:
        cols.append(base_label)
    cols.append(head_label)
    if has_base:
        cols.append("Change")
    cols.append(f"vs standard {std_short}")
    out += [
        "",
        f"{heading}# Free-threaded Python",
        "",
        *textwrap.wrap(
            f"The same builds on free-threaded Python {ft}. Goal: as fast as or "
            f"faster than standard {std_short} on every workload (✓ within "
            f"{NOISE_PCT:.0f}%; above 1× is faster).",
            width=80,
        ),
        "",
        "| " + " | ".join(cols) + " |",
        "|---|" + "---:|" * (len(cols) - 1),
    ]
    for wid in wids:
        times = perf["workloads"][wid]
        row = [NTC_WORKLOADS[wid]]
        if has_base:
            row.append(_fmt_s(times["base_ft"]))
        row.append(_fmt_s(times["head_ft"]))
        if has_base:
            row.append(_fmt_change(times["base_ft"], times["head_ft"]))
        row.append(_fmt_ft(times["head"], times["head_ft"]))
        out.append("| " + " | ".join(row) + " |")
    return out


def _fmt_mb(value: float | None) -> str:
    return "—" if value is None else f"{value / 2**20:.0f} MB"


def _fmt_cpu(value: float | None) -> str:
    return "—" if value is None else _fmt_s(value)


def _fmt_ratio(other: float | None, head: float | None, word: str) -> str:
    """`0.42× textfsm`-style comparison (below 1× uses less)."""
    if not other or head is None:
        return "—"
    return f"{head / other:.2f}× {word}"


def _resource_header(
    title: str,
    *,
    base_label: str,
    head_label: str,
    std: str,
    has_base: bool,
    has_up: bool,
    has_ft: bool,
) -> list[str]:
    cols = [title]
    if has_base:
        cols.append(base_label)
    cols.append(head_label)
    if has_base:
        cols.append("Change")
    if has_up:
        cols.append("vs textfsm")
    if has_ft:
        cols.append(f"{std}t vs {std}")
    return [
        "| " + " | ".join(cols) + " |",
        "|---|" + "---:|" * (len(cols) - 1),
    ]


def _resource_row(
    wid: str,
    vals: dict[str, float | None],
    fmt: Callable[[float | None], str],
    *,
    std: str,
    has_base: bool,
    has_up: bool,
    has_ft: bool,
) -> str:
    head = vals.get("head")
    row = [NTC_WORKLOADS[wid]]
    if has_base:
        row.append(fmt(vals.get("base")))
    row.append(fmt(head))
    if has_base:
        base = vals.get("base")
        row.append(_fmt_change(base, head) if base and head else "—")
    if has_up:
        row.append(_fmt_ratio(vals.get("upstream"), head, "textfsm"))
    if has_ft:
        row.append(_fmt_ratio(head, vals.get("head_ft"), std))
    return "| " + " | ".join(row) + " |"


def _render_resource_table(
    res: dict[str, dict[str, dict[str, float | None]]],
    wids: list[str],
    key: str,
    title: str,
    fmt: Callable[[float | None], str],
    *,
    base_label: str,
    head_label: str,
    std: str,
    has_base: bool,
    has_up: bool,
    has_ft: bool,
) -> list[str]:
    lines = _resource_header(
        title,
        base_label=base_label,
        head_label=head_label,
        std=std,
        has_base=has_base,
        has_up=has_up,
        has_ft=has_ft,
    )
    for wid in wids:
        vals = {impl: res[wid][impl][key] for impl in res[wid]}
        lines.append(
            _resource_row(
                wid,
                vals,
                fmt,
                std=std,
                has_base=has_base,
                has_up=has_up,
                has_ft=has_ft,
            ),
        )
    return lines


def _render_resources(
    perf: dict[str, Any],
    base_label: str,
    head_label: str,
    heading: str,
) -> list[str]:
    res = perf["resources"]
    wids = [w for w in NTC_WORKLOADS if w in res]
    first = res[wids[0]]
    has_base = "base" in first
    has_up = "upstream" in first
    has_ft = "head_ft" in first
    std = ".".join(perf["python_version"].split(".")[:2])
    table_opts: dict[str, Any] = {
        "base_label": base_label,
        "head_label": head_label,
        "std": std,
        "has_base": has_base,
        "has_up": has_up,
        "has_ft": has_ft,
    }
    return [
        "",
        f"{heading}# Resource usage",
        "",
        *textwrap.wrap(
            "Peak memory (RSS) of each workload process and CPU time (all threads, "
            "user + system) per run, on the same builds. Below 1× uses less.",
            width=80,
        ),
        "",
        *_render_resource_table(res, wids, "peak_rss_bytes", "Peak memory", _fmt_mb, **table_opts),
        "",
        *_render_resource_table(res, wids, "cpu_s", "CPU time", _fmt_cpu, **table_opts),
    ]


def render_pr_comment(
    *,
    head_cov: dict[str, Any] | None,
    base_cov: dict[str, Any] | None,
    perf: dict[str, Any] | None,
    skipped: bool = False,
) -> str:
    if skipped:
        # CI skipped coverage and perf (no change to what they measure); this
        # replaces the numbers an earlier run of the PR may have posted.
        return (
            f"{COMMENT_MARKER}\n## Impact\n\n"
            "Not measured: this PR does not change the Rust core, the Python "
            "package, their build configuration or lockfiles, or the measuring "
            "scripts, so CI did not compare coverage or performance with the "
            "base branch.\n"
        )
    base_rev = base_cov.get("rev") if base_cov else None
    head_rev = head_cov.get("rev") if head_cov else None
    footer = (
        f"<sub>base → head: `{base_rev}` → `{head_rev}`</sub>\n" if base_rev and head_rev else ""
    )
    body = render(
        head_cov=head_cov,
        base_cov=base_cov,
        perf=perf,
        base_label="base",
        head_label="this PR",
        heading="##",
    )
    return f"{COMMENT_MARKER}\n## Impact\n\n{body}\n{footer}"


# CLI -----------------------------------------------------------------------


def _load(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {path}", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("coverage", help="line coverage of one source tree")
    c.add_argument("--src", type=Path, default=ROOT)
    c.add_argument("--name", default="head", help="label for build dirs")
    c.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("perf", help="ntc-templates timings, base vs head")
    p.add_argument("--head-src", type=Path, default=ROOT)
    p.add_argument("--base-src", type=Path, default=None)
    p.add_argument("--upstream", default="textfsm==2.1.1", help='"" to skip')
    p.add_argument("--rounds", type=int, default=5)
    p.add_argument(
        "--no-free-threaded",
        action="store_true",
        help="skip the free-threaded (e.g. 3.15t) builds",
    )
    p.add_argument("--out", type=Path, required=True)

    r = sub.add_parser("report", help="render JSON results as a PR comment")
    r.add_argument("--head-cov", type=Path)
    r.add_argument("--base-cov", type=Path)
    r.add_argument("--perf", type=Path)
    r.add_argument(
        "--skipped",
        action="store_true",
        help="CI skipped coverage and perf: say so instead of showing results",
    )
    r.add_argument("--out", type=Path, required=True)

    args = ap.parse_args(argv)
    if args.cmd == "coverage":
        _write_json(args.out, measure_coverage(args.src, args.name))
    elif args.cmd == "perf":
        _write_json(
            args.out,
            measure_perf(
                base_src=args.base_src,
                head_src=args.head_src,
                upstream_spec=args.upstream or None,
                rounds=args.rounds,
                free_threaded=not args.no_free_threaded,
            ),
        )
    else:
        text = render_pr_comment(
            head_cov=_load(args.head_cov),
            base_cov=_load(args.base_cov),
            perf=_load(args.perf),
            skipped=args.skipped,
        )
        args.out.write_text(text, encoding="utf-8")
        print(text)


if __name__ == "__main__":
    main()
