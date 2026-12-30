"""Benchmark workloads, run as whole processes so hyperfine can time them.

Each workload uses whichever `textfsm` the running interpreter imports, so the
same command compares upstream textfsm, this working tree and any other build
(see compare.sh and update_docs.py). Timings include interpreter start-up and
imports, i.e. what users experience; use --repeat / --passes to weight
steady-state throughput, or `measure` for structured in-process timings.

  python scripts/bench/workload.py oneshot
  python scripts/bench/workload.py parse --case nxos_bgp --repeat 50
  python scripts/bench/workload.py ntc --passes 3
  python scripts/bench/workload.py threads --threads 4
  python scripts/bench/workload.py measure --only core
  python scripts/bench/workload.py measure --only ntc_threads

`ntc_threads` runs ntc-templates `parse_output` over every test file split
across 4 threads (warm cache). It is the workload where free-threaded Python
(3.15t) should beat the standard build, which serialises the Python half of
each parse on the GIL.
"""

import argparse
import importlib
import io
import json
import platform
import statistics
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
NTC = ROOT / "reference" / "ntc-templates"
TPL = NTC / "ntc_templates" / "templates"
RAW = NTC / "tests"

# name -> (template, raw input) inside the ntc-templates checkout
CASES = {
    "ios_interfaces": (
        "cisco_ios_show_interfaces.textfsm",
        "cisco_ios/show_interfaces/cisco_ios_show_interfaces.raw",
    ),
    "brocade_interfaces": (
        "brocade_fastiron_show_interfaces.textfsm",
        "brocade_fastiron/show_interfaces/brocade_fastiron_show_interfaces1.raw",
    ),
    "nxos_bgp": (
        "cisco_nxos_show_ip_bgp_neighbors.textfsm",
        "cisco_nxos/show_ip_bgp_neighbors/cisco_nxos_show_ip_bgp_neighbors.raw",
    ),
    "ios_version": (
        "cisco_ios_show_version.textfsm",
        "cisco_ios/show_version/cisco_ios_show_version.raw",
    ),
}


def ntc_templates_ref() -> dict[str, str]:
    """Version, commit and commit date of the ntc-templates checkout."""
    ref = {"version": "", "commit": "", "date": ""}
    try:
        with (NTC / "pyproject.toml").open("rb") as f:
            data = tomllib.load(f)
        ref["version"] = str(
            data.get("project", {}).get("version")
            or data.get("tool", {}).get("poetry", {}).get("version", "")
        )
    except (OSError, tomllib.TOMLDecodeError):
        pass
    res = subprocess.run(
        ["git", "-C", str(NTC), "log", "-1", "--format=%h %cs"],
        text=True,
        capture_output=True,
        check=False,
    )
    if res.returncode == 0 and res.stdout.strip():
        ref["commit"], _, ref["date"] = res.stdout.strip().partition(" ")
    return ref


def ntc_templates_label(ref: dict[str, str] | None) -> str:
    """E.g. `ntc-templates 9.4.0 (06fa333, 2026-11-19)`."""
    if not ref:
        return "ntc-templates"
    label = "ntc-templates"
    if ref.get("version"):
        label += f" {ref['version']}"
    detail = ", ".join(x for x in (ref.get("commit"), ref.get("date")) if x)
    return f"{label} ({detail})" if detail else label


def load(case: str) -> tuple[str, str]:
    tpl, raw = CASES[case]
    template = (TPL / tpl).read_text(encoding="utf-8")
    text = (RAW / raw).read_text(encoding="utf-8")
    return template, text


def parse_once(
    textfsm: ModuleType,
    template: str,
    text: str,
    *,
    dicts: bool = False,
) -> list[Any]:
    fsm = textfsm.TextFSM(io.StringIO(template))
    if dicts:
        return fsm.ParseTextToDicts(text)
    return fsm.ParseText(text)


def ntc_cases() -> list[tuple[str, str, str]]:
    cases = []
    for raw in sorted(RAW.glob("*/*/*.raw")):
        plat, command = raw.relative_to(RAW).parts[:2]
        cases.append(
            (plat, " ".join(command.split("_")), raw.read_text(encoding="utf-8")),
        )
    return cases


def peak_rss_bytes() -> int | None:
    """Peak resident memory of this process so far (None where unsupported)."""
    try:
        import resource  # pylint: disable=import-outside-toplevel
    except ImportError:  # Windows
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024  # Linux: KiB


class _Clock:
    """Wall time and process CPU time (all threads, user + system)."""

    def __init__(self) -> None:
        self.wall0 = time.perf_counter()
        self.cpu0 = time.process_time()

    def stop(self) -> tuple[float, float]:
        return time.perf_counter() - self.wall0, time.process_time() - self.cpu0


def _summarize(
    samples: list[float],
    rows: int,
    unit_label: str,
    cpu_samples: list[float] | None = None,
) -> dict[str, Any]:
    return {
        # CPU time per sample (median); above median_s when threads overlap.
        "cpu_s": statistics.median(cpu_samples) if cpu_samples else None,
        "mean_s": statistics.fmean(samples),
        "median_s": statistics.median(samples),
        "stddev_s": statistics.stdev(samples) if len(samples) > 1 else 0.0,
        "min_s": min(samples),
        "max_s": max(samples),
        "rows": rows,
        "unit_label": unit_label,
    }


def _time_rounds(
    fn: Callable[[], int],
    *,
    warmup: int,
    rounds: int,
    iters_per_round: int,
    unit_label: str,
) -> dict[str, Any]:
    for _ in range(warmup):
        fn()
    samples: list[float] = []
    cpu_samples: list[float] = []
    rows = 0
    for _ in range(rounds):
        clock = _Clock()
        round_rows = 0
        for _ in range(iters_per_round):
            round_rows = fn()
        wall, cpu = clock.stop()
        samples.append(wall / iters_per_round)
        cpu_samples.append(cpu / iters_per_round)
        rows = round_rows
    return _summarize(samples, rows, unit_label, cpu_samples)


def _run_thread_batch(
    textfsm: ModuleType,
    template: str,
    text: str,
    *,
    num_threads: int,
    total: int,
) -> int:
    per = max(1, total // num_threads)
    counts = [0] * num_threads

    def Work(idx: int) -> None:
        count = 0
        for _ in range(per):
            count += len(parse_once(textfsm, template, text))
        counts[idx] = count

    workers = [threading.Thread(target=Work, args=(i,)) for i in range(num_threads)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    return sum(counts)


def _measure_core(textfsm: ModuleType, scale: float) -> dict[str, Any]:
    def Scaled(n: int) -> int:
        return max(1, round(n * scale))

    results: dict[str, Any] = {}

    # 1. cisco_ios show interfaces: construct + ParseText
    tpl_ios, txt_ios = load("ios_interfaces")
    results["ios_interfaces"] = _time_rounds(
        lambda: len(parse_once(textfsm, tpl_ios, txt_ios)),
        warmup=Scaled(10),
        rounds=Scaled(7),
        iters_per_round=Scaled(50),
        unit_label="per parse",
    )

    # 2. brocade show interfaces (3.2k lines): Reset + ParseText
    tpl_brocade, txt_brocade = load("brocade_interfaces")
    fsm_brocade = textfsm.TextFSM(io.StringIO(tpl_brocade))

    def RunBrocade() -> int:
        fsm_brocade.Reset()
        return len(fsm_brocade.ParseText(txt_brocade))

    results["brocade_interfaces"] = _time_rounds(
        RunBrocade,
        warmup=Scaled(2),
        rounds=Scaled(7),
        iters_per_round=Scaled(5),
        unit_label="per parse",
    )

    # 3. nxos show ip bgp neighbors (3.5k lines): Reset + ParseText
    tpl_nxos, txt_nxos = load("nxos_bgp")
    fsm_nxos = textfsm.TextFSM(io.StringIO(tpl_nxos))

    def RunNxos() -> int:
        fsm_nxos.Reset()
        return len(fsm_nxos.ParseText(txt_nxos))

    results["nxos_bgp"] = _time_rounds(
        RunNxos,
        warmup=Scaled(2),
        rounds=Scaled(7),
        iters_per_round=Scaled(10),
        unit_label="per parse",
    )

    # 4. nxos show ip bgp neighbors (3.5k lines): Reset + ParseTextToDicts
    def RunNxosDicts() -> int:
        fsm_nxos.Reset()
        return len(fsm_nxos.ParseTextToDicts(txt_nxos))

    results["nxos_bgp_dicts"] = _time_rounds(
        RunNxosDicts,
        warmup=Scaled(2),
        rounds=Scaled(7),
        iters_per_round=Scaled(10),
        unit_label="per parse",
    )

    # 5. 32 x nxos bgp parses across 4 threads (construct + ParseText)
    _run_thread_batch(textfsm, tpl_nxos, txt_nxos, num_threads=4, total=8)
    batch_samples: list[float] = []
    batch_cpu: list[float] = []
    batch_rows = 0
    for _ in range(Scaled(5)):
        clock = _Clock()
        batch_rows = _run_thread_batch(
            textfsm,
            tpl_nxos,
            txt_nxos,
            num_threads=4,
            total=32,
        )
        wall, cpu = clock.stop()
        batch_samples.append(wall)
        batch_cpu.append(cpu)
    results["threads"] = _summarize(batch_samples, batch_rows, "32 parses", batch_cpu)

    return results


def _measure_ntc(
    textfsm: ModuleType,
    cases: list[tuple[str, str, str]],
    *,
    warm: bool,
    scale: float,
) -> dict[str, Any]:
    from ntc_templates.parse import parse_output  # pylint: disable=import-outside-toplevel

    if warm:
        if hasattr(textfsm, "_core"):
            textfsm._core.set_cache_size(2048)
        for plat, command, data in cases:
            parse_output(platform=plat, command=command, data=data)
    elif cases:
        plat, command, data = cases[0]
        parse_output(platform=plat, command=command, data=data)

    passes = max(1, round(2 * scale))
    samples: list[float] = []
    cpu_samples: list[float] = []
    rows = 0
    for _ in range(passes):
        if not warm and hasattr(textfsm, "_core"):
            textfsm._core.cache_clear()
        clock = _Clock()
        pass_rows = 0
        for plat, command, data in cases:
            pass_rows += len(parse_output(platform=plat, command=command, data=data))
        wall, cpu = clock.stop()
        samples.append(wall)
        cpu_samples.append(cpu)
        rows = pass_rows
    return _summarize(samples, rows, f"{len(cases)} files", cpu_samples)


NTC_THREADS = 4


def _measure_ntc_threads(
    textfsm: ModuleType,
    cases: list[tuple[str, str, str]],
    *,
    scale: float,
) -> dict[str, Any]:
    from ntc_templates.parse import parse_output  # pylint: disable=import-outside-toplevel

    if hasattr(textfsm, "_core"):
        textfsm._core.set_cache_size(2048)
    for plat, command, data in cases:  # warm the template cache
        parse_output(platform=plat, command=command, data=data)

    def Work(idx: int, counts: list[int]) -> None:
        rows = 0
        for plat, command, data in cases[idx::NTC_THREADS]:
            rows += len(parse_output(platform=plat, command=command, data=data))
        counts[idx] = rows

    passes = max(1, round(2 * scale))
    samples: list[float] = []
    cpu_samples: list[float] = []
    rows = 0
    for _ in range(passes):
        counts = [0] * NTC_THREADS
        workers = [threading.Thread(target=Work, args=(i, counts)) for i in range(NTC_THREADS)]
        clock = _Clock()
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        wall, cpu = clock.stop()
        samples.append(wall)
        cpu_samples.append(cpu)
        rows = sum(counts)
    return _summarize(samples, rows, f"{len(cases)} files, {NTC_THREADS} threads", cpu_samples)


def run_measure(
    textfsm: ModuleType,
    *,
    only: str | None,
    scale: float,
) -> dict[str, Any]:
    cases = ntc_cases() if only in (None, "ntc_cold", "ntc_warm", "ntc_threads") else []
    ntc_count = len(cases) if cases else len(list(RAW.glob("*/*/*.raw")))
    # Interpreter and textfsm imported; ntc-templates (imported by its
    # workloads) and everything the workloads allocate count towards the peak.
    baseline_rss = peak_rss_bytes()
    workloads: dict[str, Any] = {}
    if only in (None, "core"):
        workloads.update(_measure_core(textfsm, scale))
    if only in (None, "ntc_cold"):
        workloads["ntc_cold"] = _measure_ntc(
            textfsm,
            cases,
            warm=False,
            scale=scale,
        )
    if only in (None, "ntc_warm"):
        workloads["ntc_warm"] = _measure_ntc(
            textfsm,
            cases,
            warm=True,
            scale=scale,
        )
    if only in (None, "ntc_threads"):
        workloads["ntc_threads"] = _measure_ntc_threads(
            textfsm,
            cases,
            scale=scale,
        )
    gil_check = getattr(sys, "_is_gil_enabled", None)
    return {
        "impl": "textfsm2" if hasattr(textfsm, "_core") else "upstream",
        # False on a free-threaded build that kept the GIL disabled.
        "gil_enabled": gil_check() if gil_check else True,
        "python_version": platform.python_version(),
        "textfsm_version": getattr(textfsm, "__version__", ""),
        "ntc_files": ntc_count,
        "ntc_templates": ntc_templates_ref(),
        # Peak RSS of the whole process: run one workload per process (`--only`)
        # to attribute it. baseline_rss_bytes is the peak before any workload.
        "baseline_rss_bytes": baseline_rss,
        "peak_rss_bytes": peak_rss_bytes(),
        "workloads": workloads,
    }


def _build_parser() -> argparse.ArgumentParser:
    doc = __doc__ or ""
    ap = argparse.ArgumentParser(description=doc.splitlines()[0])
    sub = ap.add_subparsers(dest="workload", required=True)
    sub.add_parser(
        "oneshot",
        help="one typical parse: start-up + compile + parse",
    )
    p = sub.add_parser("parse", help="construct + ParseText, repeated")
    p.add_argument("--case", choices=sorted(CASES), default="nxos_bgp")
    p.add_argument("--repeat", type=int, default=50)
    p.add_argument("--dicts", action="store_true", help="use ParseTextToDicts")
    n = sub.add_parser(
        "ntc",
        help="ntc_templates.parse_output over every test file",
    )
    n.add_argument("--passes", type=int, default=1)
    t = sub.add_parser("threads", help="repeated parses split across threads")
    t.add_argument("--case", choices=sorted(CASES), default="nxos_bgp")
    t.add_argument("--threads", type=int, default=4)
    t.add_argument("--total", type=int, default=64)
    m = sub.add_parser(
        "measure",
        help="emit structured JSON benchmark measurements to stdout",
    )
    m.add_argument(
        "--only",
        choices=["core", "ntc_cold", "ntc_warm", "ntc_threads"],
        default=None,
    )
    m.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--check", action="store_true", help="print a result summary")
    return ap


def _run_workload(textfsm: ModuleType, args: argparse.Namespace) -> int:
    if args.workload == "oneshot":
        return len(parse_once(textfsm, *load("ios_version")))
    if args.workload == "parse":
        template, text = load(args.case)
        return sum(
            len(parse_once(textfsm, template, text, dicts=args.dicts)) for _ in range(args.repeat)
        )
    if args.workload == "ntc":
        from ntc_templates.parse import parse_output  # pylint: disable=import-outside-toplevel

        cases = ntc_cases()
        return sum(
            len(parse_output(platform=plat, command=command, data=data))
            for _ in range(args.passes)
            for plat, command, data in cases
        )
    if args.workload == "threads":
        template, text = load(args.case)
        return _run_thread_batch(
            textfsm,
            template,
            text,
            num_threads=args.threads,
            total=args.total,
        )
    return 0


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)

    if not (NTC / "pyproject.toml").is_file():
        sys.exit(f"needs the ntc-templates submodule at {NTC} (run `make refs`)")

    try:
        import textfsm2 as textfsm  # pylint: disable=import-outside-toplevel

        textfsm.alias_textfsm()
    except ModuleNotFoundError:
        textfsm = importlib.import_module("textfsm")

    if args.workload == "measure":
        print(
            json.dumps(
                run_measure(textfsm, only=args.only, scale=args.scale),
                indent=2,
            ),
        )
        return

    rows = _run_workload(textfsm, args)

    if args.check:
        impl = "textfsm2" if hasattr(textfsm, "_core") else "upstream"
        print(f"{impl} {args.workload}: {rows} rows ({textfsm.__file__})")


if __name__ == "__main__":
    main()
