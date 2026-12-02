"""Run release benchmarks against upstream textfsm and update docs/README.

Builds a release wheel into an isolated `.bench/venv-current` (never the
editable dev build), compares it against upstream `textfsm` in
`.bench/venv-upstream`, writes `.bench/results/summary.json`, generates the
light/dark ntc-templates SVG charts in `docs/assets/`, and updates the
benchmark sections in `README.md`, `docs/index.md`, and
`docs/reference/benchmarks.md`.

  uv run --no-sync python scripts/bench/update_docs.py
  uv run --no-sync python scripts/bench/update_docs.py --skip-build
  uv run --no-sync python scripts/bench/update_docs.py --from-json .bench/results/summary.json
"""

import argparse
import html
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import textwrap
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

sys.path.insert(0, str(Path(__file__).resolve().parent))

import workload

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / ".bench"
WORKLOAD = Path(__file__).resolve().parent / "workload.py"
ASSETS_DIR = ROOT / "docs" / "assets"
CHART_LIGHT_NAME = "benchmark-ntc-light.svg"
CHART_DARK_NAME = "benchmark-ntc-dark.svg"

_CHART_FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
_AXIS_STEPS = (0.1, 0.2, 0.5, 1.0, 2.0, 2.5, 5.0, 10.0, 20.0, 25.0, 50.0, 100.0)
_CHART_THEMES: dict[Literal["light", "dark"], dict[str, str]] = {
    "light": {
        "title": "#0f172a",
        "subtitle": "#475569",
        "label": "#0f172a",
        "label_muted": "#475569",
        "grid": "#64748b",
        "grid_opacity": "0.22",
        "spine": "#64748b",
        "spine_opacity": "0.45",
        "divider": "#64748b",
        "divider_opacity": "0.22",
        "tick": "#475569",
        "footer": "#64748b",
        "bar_warm": "#1975d2",
        "val_warm": "#155fa8",
        "bar_cold": "#3b9eff",
        "val_cold": "#1975d2",
        "bar_base": "#94a3b8",
        "val_base": "#475569",
    },
    "dark": {
        "title": "#f1f5f9",
        "subtitle": "#94a3b8",
        "label": "#f1f5f9",
        "label_muted": "#cbd5e1",
        "grid": "#94a3b8",
        "grid_opacity": "0.20",
        "spine": "#94a3b8",
        "spine_opacity": "0.42",
        "divider": "#94a3b8",
        "divider_opacity": "0.20",
        "tick": "#94a3b8",
        "footer": "#94a3b8",
        "bar_warm": "#60a5fa",
        "val_warm": "#bfdbfe",
        "bar_cold": "#38bdf8",
        "val_cold": "#bae6fd",
        "bar_base": "#64748b",
        "val_base": "#cbd5e1",
    },
}

CORE_ORDER = (
    "ios_interfaces",
    "brocade_interfaces",
    "nxos_bgp",
    "nxos_bgp_dicts",
    "threads",
    "ntc_cold",
    "ntc_warm",
)
# Workloads compared between standard and free-threaded Python (3.15/3.15t).
FT_ORDER = (*CORE_ORDER, "ntc_threads")
# Free-threaded counts as "same or better" within this margin (timing noise).
FT_TOLERANCE_PCT = 5.0
SINGLE_THREAD_IDS = (
    "ios_interfaces",
    "brocade_interfaces",
    "nxos_bgp",
    "nxos_bgp_dicts",
)


def _find_tool(name: str) -> str:
    local = ROOT / ".venv" / "bin" / name
    if local.is_file():
        return str(local)
    found = shutil.which(name)
    if found:
        return found
    msg = f'{name} not found: run "uv sync --group dev"'
    raise FileNotFoundError(msg)


def _venv_python(venv: Path) -> Path:
    posix = venv / "bin" / "python"
    if posix.exists():
        return posix
    win = venv / "Scripts" / "python.exe"
    if win.exists():
        return win
    return posix


def _python_version() -> str:
    pv = ROOT / ".python-version"
    if pv.is_file():
        text = pv.read_text(encoding="utf-8").strip().removesuffix("t")
        if text:
            return text
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def _python_version_spec() -> str:
    # Standard (GIL) build: a bare `3.15` may resolve to a free-threaded 3.15t.
    return f"{_python_version()}+gil"


def _ft_version_spec() -> str:
    return f"{_python_version()}t"


def _run(
    cmd: list[str],
    *,
    cwd: Path = ROOT,
    env: dict[str, str] | None = None,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    merged_env = dict(os.environ)
    if env:
        merged_env.update(env)
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=merged_env,
        text=True,
        capture_output=capture,
        check=True,
    )


def _ensure_venv(uv: str, name: str, py_spec: str) -> Path:
    venv = BENCH / f"venv-{name}"
    py = _venv_python(venv)
    if not py.exists():
        _run([uv, "venv", "-q", "-p", py_spec, str(venv)])
    # Always (re)install: a venv kept from an older checkout path, or from
    # before a submodule bump, would point at the wrong ntc-templates.
    _run(
        [
            uv,
            "pip",
            "install",
            "-q",
            "--reinstall",
            "--no-deps",
            "-e",
            str(ROOT / "reference" / "ntc-templates"),
        ],
        env={"VIRTUAL_ENV": str(venv)},
    )
    return venv


def _venv_has_textfsm2(venv: Path) -> bool:
    return (venv / "bin" / "textfsm2").exists() or (venv / "Scripts" / "textfsm2.exe").exists()


def _prepare_venvs(
    *,
    skip_build: bool,
    upstream_spec: str,
) -> tuple[Path, Path, Path]:
    if not (ROOT / "reference" / "ntc-templates" / "pyproject.toml").is_file():
        msg = f"needs the ntc-templates submodule at {ROOT / 'reference' / 'ntc-templates'}"
        raise FileNotFoundError(msg)

    up_venv = BENCH / "venv-upstream"
    cur_venv = BENCH / "venv-current"
    ft_venv = BENCH / "venv-current-ft"
    if skip_build:
        if not all(_venv_python(v).exists() for v in (up_venv, cur_venv, ft_venv)):
            msg = "missing .bench venvs; re-run without --skip-build"
            raise FileNotFoundError(msg)
        return _venv_python(up_venv), _venv_python(cur_venv), _venv_python(ft_venv)

    if cur_venv.exists() and not _venv_has_textfsm2(cur_venv):
        shutil.rmtree(cur_venv)

    uv = _find_tool("uv")
    maturin = _find_tool("maturin")
    py_spec = _python_version_spec()

    up_venv = _ensure_venv(uv, "upstream", py_spec)
    _run(
        [uv, "pip", "install", "-q", upstream_spec],
        env={"VIRTUAL_ENV": str(up_venv)},
    )

    cur_venv = _ensure_venv(uv, "current", py_spec)
    wheels = BENCH / "wheels" / "current"
    if wheels.exists():
        shutil.rmtree(wheels)
    wheels.mkdir(parents=True, exist_ok=True)
    print("Building release wheel for benchmarks...", file=sys.stderr)
    _run([maturin, "build", "--release", "-q", "-o", str(wheels)])
    whl_files = sorted(wheels.glob("*.whl"))
    if not whl_files:
        msg = f"no wheel produced in {wheels}"
        raise FileNotFoundError(msg)
    _run(
        [uv, "pip", "install", "-q", "--reinstall", "--no-deps", str(whl_files[0])],
        env={"VIRTUAL_ENV": str(cur_venv)},
    )

    # The same sources on the free-threaded build (3.15t): a version-specific
    # wheel, since abi3 does not cover free-threaded interpreters.
    if ft_venv.exists():
        shutil.rmtree(ft_venv)
    ft_venv = _ensure_venv(uv, "current-ft", _ft_version_spec())
    ft_wheels = BENCH / "wheels" / "current-ft"
    if ft_wheels.exists():
        shutil.rmtree(ft_wheels)
    print("Building free-threaded release wheel...", file=sys.stderr)
    _run(
        [
            maturin,
            "build",
            "--release",
            "-q",
            "-o",
            str(ft_wheels),
            "-i",
            str(_venv_python(ft_venv)),
        ]
    )
    _run(
        [
            uv,
            "pip",
            "install",
            "-q",
            "--reinstall",
            "--no-deps",
            str(min(ft_wheels.glob("*.whl"))),
        ],
        env={"VIRTUAL_ENV": str(ft_venv)},
    )
    return _venv_python(up_venv), _venv_python(cur_venv), _venv_python(ft_venv)


def _measure_py(
    py: Path,
    only: str,
    *,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    res = _run(
        [str(py), "-P", str(WORKLOAD), "measure", "--only", only],
        env=extra_env,
        capture=True,
    )
    return json.loads(res.stdout)


def _measure_oneshot(
    hyperfine: str,
    up_py: Path,
    cur_py: Path,
    *,
    runs: int,
) -> dict[str, Any]:
    results_dir = BENCH / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    out_json = results_dir / "oneshot.json"
    _run(
        [
            hyperfine,
            "-N",
            "--warmup",
            "2",
            "--runs",
            str(runs),
            "--export-json",
            str(out_json),
            "-n",
            "upstream",
            f"{up_py} -P {WORKLOAD} oneshot",
            "-n",
            "current",
            f"{cur_py} -P {WORKLOAD} oneshot",
        ],
    )
    data = json.loads(out_json.read_text(encoding="utf-8"))
    by_name = {entry["name"]: entry["summary"] for entry in data["results"]}
    up = by_name["upstream"]
    cur = by_name["current"]
    up_wall = up["time_wall_clock"]
    cur_wall = cur["time_wall_clock"]
    up_rss = up.get("memory_peak_resident")
    cur_rss = cur.get("memory_peak_resident")
    return {
        "upstream_mean_s": up_wall["mean"],
        "upstream_stddev_s": up_wall["stddev"],
        "current_mean_s": cur_wall["mean"],
        "current_stddev_s": cur_wall["stddev"],
        "upstream_rss_bytes": up_rss["mean"] if up_rss else None,
        "current_rss_bytes": cur_rss["mean"] if cur_rss else None,
    }


def _detect_cpu() -> str:
    system = platform.system()
    if system == "Darwin":
        res = subprocess.run(
            ["sysctl", "-n", "machdep.cpu.brand_string"],
            text=True,
            capture_output=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    elif system == "Linux":
        cpuinfo = Path("/proc/cpuinfo")
        if cpuinfo.is_file():
            for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("model name"):
                    _, _, val = line.partition(":")
                    if val.strip():
                        return val.strip()
    proc = platform.processor().strip()
    return proc or platform.machine()


def _geomean(values: list[float]) -> float:
    return math.exp(sum(math.log(v) for v in values) / len(values))


def _workload_label(wid: str, ntc_files: int) -> str:
    labels = {
        "ios_interfaces": "cisco_ios `show interfaces`: construct + ParseText",
        "brocade_interfaces": "brocade `show interfaces` (3.2k lines): ParseText",
        "nxos_bgp": "nxos `show ip bgp neighbors` (3.5k lines): ParseText",
        "nxos_bgp_dicts": ("nxos `show ip bgp neighbors` (3.5k lines): ParseTextToDicts"),
        "threads": "32 × nxos bgp parses on 4 threads",
        "ntc_cold": (f"ntc-templates `parse_output` ({ntc_files:,} files, cold cache)"),
        "ntc_warm": (f"ntc-templates `parse_output` ({ntc_files:,} files, warm cache)"),
        "ntc_threads": (
            f"ntc-templates `parse_output` ({ntc_files:,} files, warm cache, 4 threads)"
        ),
    }
    return labels[wid]


def collect_summary(
    *,
    skip_build: bool,
    upstream_spec: str,
    runs: int,
) -> dict[str, Any]:
    up_py, cur_py, ft_py = _prepare_venvs(
        skip_build=skip_build,
        upstream_spec=upstream_spec,
    )
    hyperfine = _find_tool("hyperfine")

    print("Running core benchmarks (upstream)...", file=sys.stderr)
    up_core = _measure_py(up_py, "core")
    print("Running core benchmarks (textfsm2)...", file=sys.stderr)
    cur_core = _measure_py(cur_py, "core")

    print("Running ntc-templates cold benchmarks (upstream)...", file=sys.stderr)
    up_cold = _measure_py(up_py, "ntc_cold")
    print("Running ntc-templates cold benchmarks (textfsm2)...", file=sys.stderr)
    cur_cold = _measure_py(cur_py, "ntc_cold")

    print("Running ntc-templates warm benchmarks (upstream)...", file=sys.stderr)
    up_warm = _measure_py(
        up_py,
        "ntc_warm",
        extra_env={"TEXTFSM_CACHE_SIZE": "2048"},
    )
    print("Running ntc-templates warm benchmarks (textfsm2)...", file=sys.stderr)
    cur_warm = _measure_py(
        cur_py,
        "ntc_warm",
        extra_env={"TEXTFSM_CACHE_SIZE": "2048"},
    )

    print("Running oneshot process benchmark via hyperfine...", file=sys.stderr)
    oneshot = _measure_oneshot(hyperfine, up_py, cur_py, runs=runs)

    up_all: dict[str, Any] = {}
    up_all.update(up_core["workloads"])
    up_all.update(up_cold["workloads"])
    up_all.update(up_warm["workloads"])

    cur_all: dict[str, Any] = {}
    cur_all.update(cur_core["workloads"])
    cur_all.update(cur_cold["workloads"])
    cur_all.update(cur_warm["workloads"])

    ntc_files = int(cur_cold["ntc_files"])
    workloads: dict[str, Any] = {}
    for wid in CORE_ORDER:
        u = up_all[wid]
        c = cur_all[wid]
        if u["rows"] != c["rows"]:
            msg = f"row mismatch for {wid}: upstream={u['rows']} textfsm2={c['rows']}"
            raise RuntimeError(msg)
        up_s = float(u["median_s"])
        cur_s = float(c["median_s"])
        speedup = up_s / cur_s
        pct_reduction = (1.0 - cur_s / up_s) * 100.0
        workloads[wid] = {
            "label": _workload_label(wid, ntc_files),
            "unit_label": c["unit_label"],
            "rows": int(c["rows"]),
            "upstream_s": up_s,
            "current_s": cur_s,
            "upstream_mean_s": float(u["mean_s"]),
            "current_mean_s": float(c["mean_s"]),
            "speedup": speedup,
            "pct_reduction": pct_reduction,
        }

    all_speedups = [float(workloads[wid]["speedup"]) for wid in CORE_ORDER]
    st_speedups = [float(workloads[wid]["speedup"]) for wid in SINGLE_THREAD_IDS]
    overall_geomean = _geomean(all_speedups)
    overall_pct_reduction = (1.0 - 1.0 / overall_geomean) * 100.0

    print("Running ntc-templates threaded benchmarks...", file=sys.stderr)
    up_threads = _measure_py(up_py, "ntc_threads")
    cur_threads = _measure_py(cur_py, "ntc_threads")
    cur_runs = {
        "core": cur_core,
        "ntc_cold": cur_cold,
        "ntc_warm": cur_warm,
        "ntc_threads": cur_threads,
    }
    up_runs = {
        "core": up_core,
        "ntc_cold": up_cold,
        "ntc_warm": up_warm,
        "ntc_threads": up_threads,
    }
    free_threaded = collect_free_threaded(ft_py, cur_runs, ntc_files)
    resources = collect_resources(up_runs, cur_runs, free_threaded, ntc_files)

    return {
        "free_threaded": free_threaded,
        "resources": resources,
        "generated_at": datetime.now(UTC).isoformat(),
        "environment": {
            "cpu": _detect_cpu(),
            "os": platform.system(),
            "machine": platform.machine(),
            "python_version": cur_core["python_version"],
            "upstream_version": up_core["textfsm_version"] or "2.1.1",
            "textfsm2_version": cur_core["textfsm_version"],
            "ntc_files": ntc_files,
            "ntc_templates": cur_cold.get("ntc_templates"),
        },
        "workloads": workloads,
        "oneshot": oneshot,
        "overall": {
            "geomean_speedup": overall_geomean,
            "pct_reduction": overall_pct_reduction,
            "single_thread_geomean": _geomean(st_speedups),
            "single_thread_min": min(st_speedups),
            "single_thread_max": max(st_speedups),
            "threads_speedup": float(workloads["threads"]["speedup"]),
            "ntc_cold_speedup": float(workloads["ntc_cold"]["speedup"]),
            "ntc_warm_speedup": float(workloads["ntc_warm"]["speedup"]),
        },
    }


def _merge_workloads(runs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for run in runs.values():
        merged.update(run["workloads"])
    return merged


def collect_free_threaded(
    ft_py: Path,
    cur_runs: dict[str, dict[str, Any]],
    ntc_files: int,
) -> dict[str, Any]:
    """textfsm2 on free-threaded vs standard Python, every workload."""
    print("Running free-threaded benchmarks (textfsm2)...", file=sys.stderr)
    ft_runs = {
        "core": _measure_py(ft_py, "core"),
        "ntc_cold": _measure_py(ft_py, "ntc_cold"),
        "ntc_warm": _measure_py(ft_py, "ntc_warm", extra_env={"TEXTFSM_CACHE_SIZE": "2048"}),
        "ntc_threads": _measure_py(ft_py, "ntc_threads"),
    }
    if any(run.get("gil_enabled", True) for run in ft_runs.values()):
        msg = (
            f"the GIL is enabled in {ft_py}: not a free-threaded build, or an import re-enabled it"
        )
        raise RuntimeError(msg)
    ft_core = ft_runs["core"]
    ft_all = _merge_workloads(ft_runs)
    std_all = _merge_workloads(cur_runs)

    workloads: dict[str, Any] = {}
    for wid in FT_ORDER:
        std_s = float(std_all[wid]["median_s"])
        ft_s = float(ft_all[wid]["median_s"])
        if std_all[wid]["rows"] != ft_all[wid]["rows"]:
            msg = f"row mismatch for {wid} between standard and free-threaded"
            raise RuntimeError(msg)
        workloads[wid] = {
            "label": _workload_label(wid, ntc_files),
            "standard_s": std_s,
            "ft_s": ft_s,
            "speedup": std_s / ft_s,
            "same_or_better": ft_s <= std_s * (1 + FT_TOLERANCE_PCT / 100),
        }
    return {
        "python_version": ft_core["python_version"],
        # Raw resource figures, rendered in the resource tables.
        "peak_rss_bytes": {pid: run.get("peak_rss_bytes") for pid, run in ft_runs.items()},
        "cpu_s": {wid: ft_all[wid].get("cpu_s") for wid in FT_ORDER},
        "workloads": workloads,
        "same_or_better": sum(w["same_or_better"] for w in workloads.values()),
        "total": len(workloads),
        "ntc_threads_speedup": workloads["ntc_threads"]["speedup"],
    }


RESOURCE_PROCESSES = ("core", "ntc_cold", "ntc_warm", "ntc_threads")


def collect_resources(
    up_runs: dict[str, dict[str, Any]],
    cur_runs: dict[str, dict[str, Any]],
    free_threaded: dict[str, Any] | None,
    ntc_files: int,
) -> dict[str, Any]:
    """Peak memory per benchmark process and CPU time per workload."""
    ft_rss = (free_threaded or {}).get("peak_rss_bytes", {})
    ft_cpu = (free_threaded or {}).get("cpu_s", {})
    memory = {}
    for pid in RESOURCE_PROCESSES:
        memory[pid] = {
            "label": (
                "Parsing workloads 1–5 (one process)"
                if pid == "core"
                else _workload_label(pid, ntc_files)
            ),
            "upstream_bytes": up_runs[pid].get("peak_rss_bytes"),
            "current_bytes": cur_runs[pid].get("peak_rss_bytes"),
            "ft_bytes": ft_rss.get(pid),
        }
    up_all = _merge_workloads(up_runs)
    cur_all = _merge_workloads(cur_runs)
    cpu = {
        wid: {
            "label": _workload_label(wid, ntc_files),
            "upstream_s": up_all[wid].get("cpu_s"),
            "current_s": cur_all[wid].get("cpu_s"),
            "ft_s": ft_cpu.get(wid),
        }
        for wid in FT_ORDER
    }
    return {"memory": memory, "cpu": cpu}


def _fmt_mb(value: float | None) -> str:
    return "—" if not value else f"{value / 2**20:.0f} MB"


def _fmt_delta(upstream: float | None, current: float | None) -> str:
    if not upstream or current is None:
        return "—"
    return f"{(current / upstream - 1) * 100:+.0f}%"


def render_resources(summary: dict[str, Any]) -> str:
    res = summary["resources"]
    env = summary["environment"]
    baseline = env["upstream_version"]
    ft = summary.get("free_threaded")
    short = ".".join(env["python_version"].split(".")[:2])
    ft_col = f" | textfsm2 {short}t" if ft else ""
    ft_align = "---:|" if ft else ""
    lines = [
        _wrap_prose(
            "Peak memory (RSS) of each benchmark process, from interpreter start to "
            "exit, and CPU time (all threads, user + system) per run. Same machine "
            f"and builds as above; {_ntc_label(env)}. Lower is better.",
        ),
        "",
        (f"| Peak memory | textfsm {baseline} | textfsm2 {short} | Change{ft_col} |"),
        f"|---|---:|---:|---:|{ft_align}",
    ]
    for row in res["memory"].values():
        cells = [
            row["label"],
            _fmt_mb(row["upstream_bytes"]),
            _fmt_mb(row["current_bytes"]),
            _fmt_delta(row["upstream_bytes"], row["current_bytes"]),
        ]
        if ft:
            cells.append(_fmt_mb(row["ft_bytes"]))
        lines.append("| " + " | ".join(cells) + " |")
    lines += [
        "",
        (f"| CPU time | textfsm {baseline} | textfsm2 {short} | Change{ft_col} |"),
        f"|---|---:|---:|---:|{ft_align}",
    ]
    for row in res["cpu"].values():
        cells = [
            row["label"],
            _fmt_duration(row["upstream_s"]) if row["upstream_s"] else "—",
            _fmt_duration(row["current_s"]) if row["current_s"] else "—",
            _fmt_delta(row["upstream_s"], row["current_s"]),
        ]
        if ft:
            cells.append(_fmt_duration(row["ft_s"]) if row["ft_s"] else "—")
        lines.append("| " + " | ".join(cells) + " |")
    lines += [
        "",
        _wrap_prose(
            "The warm-cache rows keep up to 2,048 compiled templates in memory "
            "(`TEXTFSM_CACHE_SIZE=2048`); that cache is where most of the extra "
            "memory goes. See the notes below for trading memory against speed.",
        ),
    ]
    return "\n".join(lines)


def render_ft_table(summary: dict[str, Any]) -> str:
    ft = summary["free_threaded"]
    ver = ft["python_version"]
    short = ".".join(ver.split(".")[:2])
    lines = [
        _wrap_prose(
            f"TextFSM2 on free-threaded CPython {ver} ({short}t) against "
            f"standard CPython {ver}: same machine, same sources, release builds, "
            f"{_ntc_label(summary['environment'])}. "
            f"Goal: as fast as or faster on every workload (✓ within "
            f"{FT_TOLERANCE_PCT:.0f}%; above 1× is faster).",
        ),
        "",
        f"| Workload | Standard {short} | Free-threaded {short}t | {short}t vs {short} |",
        "|---|---:|---:|---:|",
    ]
    for wid in FT_ORDER:
        w = ft["workloads"][wid]
        mark = "✓" if w["same_or_better"] else "✗"
        lines.append(
            f"| {w['label']} | {_fmt_duration(w['standard_s'])} | "
            f"{_fmt_duration(w['ft_s'])} | {w['speedup']:.2f}× {mark} |",
        )
    return "\n".join(lines)


def _ntc_label(env: dict[str, Any], *, short: bool = False) -> str:
    """ntc-templates version (and commit) the numbers were measured with."""
    ref = env.get("ntc_templates")
    if short and ref:
        ref = {"version": ref.get("version", ""), "commit": ref.get("commit", "")}
    return workload.ntc_templates_label(ref)


# Durations from this many milliseconds (seconds, for chart labels) up get
# one decimal; shorter ones two.
_ONE_DECIMAL_FROM = 10.0
# Most ticks on the chart axis.
_MAX_TICKS = 8
# Tolerance for "a whole number of seconds" on tick labels.
_WHOLE_EPSILON = 1e-6


def _fmt_duration(seconds: float) -> str:
    if seconds >= 1.0:
        return f"{seconds:.2f} s"
    ms = seconds * 1000.0
    if ms >= _ONE_DECIMAL_FROM:
        return f"{ms:.1f} ms"
    return f"{ms:.2f} ms"


def _wrap_prose(text: str) -> str:
    return textwrap.fill(text, width=80, break_long_words=False, break_on_hyphens=False)


def _wrap_bullet(text: str) -> str:
    return textwrap.fill(
        text,
        width=80,
        initial_indent="- ",
        subsequent_indent="  ",
        break_long_words=False,
        break_on_hyphens=False,
    )


def render_summary(summary: dict[str, Any]) -> str:
    ov = summary["overall"]
    env = summary["environment"]
    baseline = env["upstream_version"]
    n = len(CORE_ORDER)
    bullets = [
        _wrap_bullet(
            f"**Overall:** {ov['geomean_speedup']:.1f}× faster than textfsm "
            f"{baseline} (geometric mean across {n} parsing, threading, and "
            f"end-to-end workloads; {ov['pct_reduction']:.1f}% less wall time).",
        ),
        _wrap_bullet(
            f"**Single-threaded parsing:** {ov['single_thread_min']:.1f}–"
            f"{ov['single_thread_max']:.1f}× faster "
            f"({ov['single_thread_geomean']:.1f}× geometric mean); "
            f"**multi-threaded (4 threads):** {ov['threads_speedup']:.1f}× faster.",
        ),
        _wrap_bullet(
            f"**ntc-templates `parse_output`:** {ov['ntc_cold_speedup']:.1f}× "
            f"faster cold, {ov['ntc_warm_speedup']:.1f}× faster warm across "
            f"{env['ntc_files']:,} test files of {_ntc_label(env, short=True)}.",
        ),
    ]
    res = summary.get("resources")
    if res:
        cpu = res["cpu"]["ntc_cold"]
        mem = res["memory"]["ntc_cold"]
        if cpu["upstream_s"] and cpu["current_s"] and mem["current_bytes"]:
            saved = (1 - cpu["current_s"] / cpu["upstream_s"]) * 100
            bullets.append(
                _wrap_bullet(
                    f"**Resources:** ntc-templates `parse_output` (cold cache) uses "
                    f"{saved:.0f}% less CPU time than textfsm {baseline}, with a peak "
                    f"of {_fmt_mb(mem['current_bytes'])} against "
                    f"{_fmt_mb(mem['upstream_bytes'])}.",
                )
            )
    ft = summary.get("free_threaded")
    if ft:
        short = ".".join(ft["python_version"].split(".")[:2])
        bullets.append(
            _wrap_bullet(
                f"**Free-threaded Python ({short}t):** `parse_output` across 4 "
                f"threads runs {ft['ntc_threads_speedup']:.1f}× faster than on "
                f"standard {short}; as fast or faster on {ft['same_or_better']} of "
                f"{ft['total']} workloads.",
            )
        )
    return "\n".join(bullets)


def _nice_axis(max_val: float) -> tuple[float, list[float]]:
    if max_val <= 0.0:
        return 1.0, [0.0, 0.5, 1.0]
    step = float(math.ceil(max_val / _MAX_TICKS))
    for candidate in _AXIS_STEPS:
        if math.ceil(max_val / candidate) <= _MAX_TICKS:
            step = candidate
            break
    n_steps = max(1, math.ceil(max_val / step))
    ticks = [round(i * step, 6) for i in range(n_steps + 1)]
    return ticks[-1], ticks


def _fmt_seconds(seconds: float) -> str:
    if seconds < _ONE_DECIMAL_FROM:
        return f"{seconds:.2f}s"
    return f"{seconds:.1f}s"


def _fmt_tick(seconds: float, step: float) -> str:
    if step >= 1.0 and abs(seconds - round(seconds)) < _WHOLE_EPSILON:
        return f"{round(seconds)}s"
    return f"{seconds:.1f}s"


def render_ntc_chart_svg(
    summary: dict[str, Any],
    *,
    theme: Literal["light", "dark"],
) -> str:
    p = _CHART_THEMES[theme]
    env = summary["environment"]
    ov = summary["overall"]
    ntc_warm = summary["workloads"]["ntc_warm"]
    ntc_cold = summary["workloads"]["ntc_cold"]
    baseline = env["upstream_version"]
    ntc_files = int(env["ntc_files"])

    warm_s = float(ntc_warm["current_s"])
    cold_s = float(ntc_cold["current_s"])
    up_s = float(ntc_warm["upstream_s"])
    warm_speedup = float(ntc_warm["speedup"])
    cold_speedup = float(ntc_cold["speedup"])

    rows = [
        (
            "textfsm2 (warm)",
            warm_s,
            f"{_fmt_seconds(warm_s)} ({warm_speedup:.1f}× faster)",
            "warm",
        ),
        (
            "textfsm2 (cold)",
            cold_s,
            f"{_fmt_seconds(cold_s)} ({cold_speedup:.1f}× faster)",
            "cold",
        ),
        (
            f"textfsm {baseline}",
            up_s,
            _fmt_seconds(up_s),
            "base",
        ),
    ]

    max_val = max(val for _, val, _, _ in rows)
    axis_max, ticks = _nice_axis(max_val)
    step = ticks[1] - ticks[0] if len(ticks) > 1 else axis_max

    width, height = 820, 294
    left, plot_w = 200, 465
    top, bottom = 70, 214
    bar_h, row_step = 28, 48

    os_label = "macOS" if env["os"] == "Darwin" else env["os"]
    title = f"ntc-templates parse_output ({ntc_files:,} files)"
    subtitle = (
        f"Total time to parse every example in {_ntc_label(env, short=True)} · lower is better"
    )
    footer = (
        f"{env['cpu']} ({os_label} {env['machine']}) · "
        f"CPython {env['python_version']} · release build · "
        f"Overall geomean: {float(ov['geomean_speedup']):.1f}× faster"
    )

    esc = html.escape
    parts = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" '
            f'viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
            f'role="img" aria-label="{esc(title, quote=True)}">'
        ),
        f"  <title>{esc(title)}</title>",
        f'  <g font-family="{esc(_CHART_FONT, quote=True)}">',
        (
            f'    <text x="16" y="28" font-size="17" font-weight="600" '
            f'fill="{p["title"]}">{esc(title)}</text>'
        ),
        (f'    <text x="16" y="48" font-size="12.5" fill="{p["subtitle"]}">{esc(subtitle)}</text>'),
    ]

    for idx, tick in enumerate(ticks):
        tx = left + (tick / axis_max) * plot_w
        if idx == 0:
            parts.append(
                f'    <line x1="{tx:.1f}" y1="{top}" x2="{tx:.1f}" y2="{bottom}" '
                f'stroke="{p["spine"]}" stroke-opacity="{p["spine_opacity"]}" '
                'stroke-width="1"/>',
            )
        else:
            parts.append(
                f'    <line x1="{tx:.1f}" y1="{top}" x2="{tx:.1f}" y2="{bottom}" '
                f'stroke="{p["grid"]}" stroke-opacity="{p["grid_opacity"]}" '
                'stroke-width="1" stroke-dasharray="3,3"/>',
            )
        tick_lbl = _fmt_tick(tick, step)
        parts.append(
            f'    <text x="{tx:.1f}" y="232" text-anchor="middle" font-size="11.5" '
            f'fill="{p["tick"]}">{esc(tick_lbl)}</text>',
        )

    axis_mid = left + plot_w / 2.0
    parts.append(
        f'    <text x="{axis_mid:.1f}" y="254" text-anchor="middle" '
        f'font-size="11.5" fill="{p["tick"]}">Elapsed time (seconds)</text>',
    )

    for idx, (label, val, val_text, kind) in enumerate(rows):
        by = top + 8 + idx * row_step
        cy = by + bar_h / 2.0
        bw = max(4.0, (val / axis_max) * plot_w)
        lbl_color = p["label_muted"] if kind == "base" else p["label"]
        lbl_weight = "400" if kind == "base" else "600"
        val_weight = "500" if kind == "base" else "600"
        bar_color = p[f"bar_{kind}"]
        val_color = p[f"val_{kind}"]
        parts.extend(
            [
                (
                    f'    <text x="{left - 14}" y="{cy:.1f}" text-anchor="end" '
                    f'dominant-baseline="central" font-size="13" '
                    f'font-weight="{lbl_weight}" fill="{lbl_color}">'
                    f"{esc(label)}</text>"
                ),
                (
                    f'    <rect x="{left}" y="{by}" width="{bw:.1f}" height="{bar_h}" '
                    f'rx="5" fill="{bar_color}"/>'
                ),
                (
                    f'    <text x="{left + bw + 10:.1f}" y="{cy:.1f}" '
                    f'dominant-baseline="central" font-size="12.5" '
                    f'font-weight="{val_weight}" fill="{val_color}">'
                    f"{esc(val_text)}</text>"
                ),
            ],
        )

    parts.extend(
        [
            (
                f'    <line x1="16" y1="268" x2="{width - 16}" y2="268" '
                f'stroke="{p["divider"]}" '
                f'stroke-opacity="{p["divider_opacity"]}" stroke-width="1"/>'
            ),
            (f'    <text x="16" y="286" font-size="11" fill="{p["footer"]}">{esc(footer)}</text>'),
            "  </g>",
            "</svg>",
            "",
        ],
    )
    return "\n".join(parts)


def write_charts(summary: dict[str, Any]) -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    outputs: tuple[tuple[Path, Literal["light", "dark"]], ...] = (
        (ASSETS_DIR / CHART_LIGHT_NAME, "light"),
        (ASSETS_DIR / CHART_DARK_NAME, "dark"),
    )
    for path, theme in outputs:
        svg = render_ntc_chart_svg(summary, theme=theme)
        existing = path.read_text(encoding="utf-8") if path.is_file() else None
        if existing == svg:
            print(f"unchanged: {path.relative_to(ROOT)}", file=sys.stderr)
        else:
            path.write_text(svg, encoding="utf-8")
            print(f"updated: {path.relative_to(ROOT)}", file=sys.stderr)


def render_chart_md(
    summary: dict[str, Any],
    *,
    style: Literal["picture", "zensical"],
    asset_prefix: str,
) -> str:
    ntc_files = int(summary["environment"]["ntc_files"])
    alt = (
        f"{_ntc_label(summary['environment'], short=True)} parse_output "
        f"({ntc_files:,} files): textfsm2 vs textfsm"
    )
    if style == "picture":
        return "\n".join(
            [
                '<p align="center">',
                "  <picture>",
                "    <source",
                '      media="(prefers-color-scheme: dark)"',
                f'      srcset="{asset_prefix}/{CHART_DARK_NAME}"',
                "    >",
                "    <source",
                '      media="(prefers-color-scheme: light)"',
                f'      srcset="{asset_prefix}/{CHART_LIGHT_NAME}"',
                "    >",
                "    <img",
                f'      alt="{html.escape(alt, quote=True)}"',
                f'      src="{asset_prefix}/{CHART_LIGHT_NAME}"',
                "    >",
                "  </picture>",
                "</p>",
            ],
        )
    return "\n".join(
        [
            f"![{alt}]({asset_prefix}/{CHART_LIGHT_NAME}#only-light)",
            f"![{alt}]({asset_prefix}/{CHART_DARK_NAME}#only-dark)",
        ],
    )


def render_table(
    summary: dict[str, Any],
    *,
    chart_style: Literal["picture", "zensical"],
    asset_prefix: str,
) -> str:
    env = summary["environment"]
    ov = summary["overall"]
    baseline = env["upstream_version"]
    cpu = env["cpu"]
    os_label = "macOS" if env["os"] == "Darwin" else env["os"]
    intro = _wrap_prose(
        f"{cpu} ({os_label} {env['machine']}), CPython {env['python_version']}, "
        f"release build (`maturin build --release`), vs `textfsm` {baseline} "
        f"from PyPI. ntc-templates workloads use {_ntc_label(env)}.",
    )
    chart_md = render_chart_md(
        summary,
        style=chart_style,
        asset_prefix=asset_prefix,
    )
    lines = [
        intro,
        "",
        chart_md,
        "",
        f"| Workload | textfsm {baseline} | textfsm2 | Speedup | Time saved |",
        "|---|---:|---:|---:|---:|",
    ]
    for wid in CORE_ORDER:
        w = summary["workloads"][wid]
        up_str = _fmt_duration(float(w["upstream_s"]))
        cur_str = _fmt_duration(float(w["current_s"]))
        lines.append(
            f"| {w['label']} | {up_str} | {cur_str} | "
            f"{w['speedup']:.1f}× | {w['pct_reduction']:.1f}% |",
        )
    lines.append(
        f"| **Overall (geometric mean across {len(CORE_ORDER)} workloads)** "
        f"| — | — | **{ov['geomean_speedup']:.1f}×** | "
        f"**{ov['pct_reduction']:.1f}%** |",
    )

    oneshot = summary["oneshot"]
    up_one = float(oneshot["upstream_mean_s"]) * 1000.0
    cur_one = float(oneshot["current_mean_s"]) * 1000.0
    rss_note = ""
    if oneshot.get("upstream_rss_bytes") and oneshot.get("current_rss_bytes"):
        up_mb = float(oneshot["upstream_rss_bytes"]) / (1024.0 * 1024.0)
        cur_mb = float(oneshot["current_rss_bytes"]) / (1024.0 * 1024.0)
        rss_note = f" (peak RSS {cur_mb:.1f} MB vs {up_mb:.1f} MB)"
    # The reason explains a slower start, so give it only when textfsm2 is
    # actually slower than textfsm here.
    reason = (
        ", because each regex is validated by CPython and compiled in Rust"
        if cur_one > up_one
        else ""
    )
    oneshot_note = _wrap_prose(
        "A short-lived process that compiles one template, parses one output, and "
        f"exits takes {cur_one:.1f} ms against textfsm's {up_one:.1f} ms"
        f"{rss_note} (`scripts/bench/compare.sh -w oneshot`){reason}.",
    )
    lines.extend(["", oneshot_note])
    return "\n".join(lines)


def _replace_marker_block(
    path: Path,
    marker: str,
    body: str,
) -> bool:
    start = f"<!-- {marker}:start -->"
    end = f"<!-- {marker}:end -->"
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(
        rf"({re.escape(start)})(?:\n.*?)?(\n{re.escape(end)})",
        re.DOTALL,
    )
    if not pattern.search(text):
        msg = f"missing {start} ... {end} markers in {path}"
        raise ValueError(msg)
    updated = pattern.sub(lambda m: f"{m.group(1)}\n{body}{m.group(2)}", text)
    if updated == text:
        return False
    path.write_text(updated, encoding="utf-8")
    return True


def update_markdown_files(summary: dict[str, Any]) -> None:
    write_charts(summary)
    summary_md = render_summary(summary)
    readme_chart_md = render_chart_md(
        summary,
        style="picture",
        asset_prefix="docs/assets",
    )
    docs_table_md = render_table(
        summary,
        chart_style="zensical",
        asset_prefix="../assets",
    )
    docs_chart_md = render_chart_md(
        summary,
        style="zensical",
        asset_prefix="assets",
    )
    targets = (
        (ROOT / "README.md", "bench-chart", readme_chart_md),
        (ROOT / "README.md", "bench-summary", summary_md),
        (ROOT / "docs" / "index.md", "bench-summary", summary_md),
        (ROOT / "docs" / "index.md", "bench-chart", docs_chart_md),
        (
            ROOT / "docs" / "reference" / "benchmarks.md",
            "bench-table",
            docs_table_md,
        ),
    )
    if summary.get("resources"):
        targets = (
            *targets,
            (
                ROOT / "docs" / "reference" / "benchmarks.md",
                "bench-resources",
                render_resources(summary),
            ),
        )
    if summary.get("free_threaded"):
        targets = (
            *targets,
            (
                ROOT / "docs" / "reference" / "benchmarks.md",
                "bench-ft",
                render_ft_table(summary),
            ),
        )
    for path, marker, content in targets:
        changed = _replace_marker_block(path, marker, content)
        state = "updated" if changed else "unchanged"
        print(f"{state}: {path.relative_to(ROOT)} [{marker}]", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--skip-build",
        action="store_true",
        help="reuse existing .bench/venv-{upstream,current} builds",
    )
    ap.add_argument(
        "--from-json",
        type=Path,
        default=None,
        help="re-render docs from an existing summary JSON without running benches",
    )
    ap.add_argument(
        "--json-out",
        type=Path,
        default=BENCH / "results" / "summary.json",
        help="where to write the JSON benchmark summary",
    )
    ap.add_argument(
        "--upstream-spec",
        default="textfsm==2.1.1",
        help="pip spec for the upstream baseline",
    )
    ap.add_argument(
        "--runs",
        type=int,
        default=10,
        help="hyperfine runs for the oneshot process benchmark",
    )
    args = ap.parse_args(argv)

    if args.from_json is not None:
        summary = json.loads(args.from_json.read_text(encoding="utf-8"))
    else:
        summary = collect_summary(
            skip_build=args.skip_build,
            upstream_spec=args.upstream_spec,
            runs=args.runs,
        )
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(summary, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"wrote {args.json_out}", file=sys.stderr)

    update_markdown_files(summary)


if __name__ == "__main__":
    main()
