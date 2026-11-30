"""Run every upstream repro against every textfsm and check the outcomes.

  uv run --no-sync python upstream/run.py

Implementations (columns):

- `2.1.1`: the released textfsm, from the `textfsm/` submodule's v2.1.1 tag;
- `main`: textfsm's main branch, the submodule checkout (`make refs`);
- `textfsm2`: this package, default settings;
- `textfsm2-opt-in`: this package with TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=1.

Each repro in `repros/` declares the outcome it expects from each
implementation (`EXPECTED`); a different outcome fails the run (exit 1).
`tests/test_upstream_repros.py` runs the same checks under pytest.
"""

import importlib.util
import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REPROS = HERE / "repros"
SUBMODULE = ROOT / "reference" / "textfsm"
EXTRACT = ROOT / ".bench" / "upstream"
RELEASED_TAG = "v2.1.1"
IMPLS = ("2.1.1", "main", "textfsm2", "textfsm2-opt-in")


def repros() -> list[Path]:
    return sorted(REPROS.glob("issue_*.py"))


def load_repro(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    if spec is None or spec.loader is None:
        msg = f"cannot load {path}"
        raise ImportError(msg)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _released_checkout() -> Path | None:
    """textfsm at the release tag, extracted from the submodule's history."""
    dest = EXTRACT / RELEASED_TAG
    if (dest / "textfsm" / "parser.py").is_file():
        return dest
    res = subprocess.run(
        ["git", "-C", str(SUBMODULE), "archive", RELEASED_TAG, "textfsm"],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        return None
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(res.stdout)) as tar:
        # Extraction filters arrived in 3.12 and 3.11.4. The archive is our own
        # pinned submodule, so older Pythons can extract it unfiltered.
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, filter="data")
        else:
            tar.extractall(dest)
    return dest


def available() -> dict[str, tuple[list[str], dict[str, str]]]:
    """Implementation -> (extra repro arguments, environment)."""
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PYTHONPATH", "TEXTFSM_SKIP_NONPARTICIPATING_GROUPS")
    }
    impls: dict[str, tuple[list[str], dict[str, str]]] = {}
    released = _released_checkout()
    if released is not None:
        impls["2.1.1"] = ([], {**base, "PYTHONPATH": str(released)})
    if (SUBMODULE / "textfsm" / "parser.py").is_file():
        impls["main"] = ([], {**base, "PYTHONPATH": str(SUBMODULE)})
    impls["textfsm2"] = (["--textfsm2"], base)
    impls["textfsm2-opt-in"] = (
        ["--textfsm2"],
        {**base, "TEXTFSM_SKIP_NONPARTICIPATING_GROUPS": "1"},
    )
    return impls


def observe(path: Path, args: list[str], env: dict[str, str]) -> str:
    """The repro's outcome, run in a fresh interpreter."""
    # -P keeps the current directory off sys.path, so `import textfsm` finds
    # only the implementation on PYTHONPATH (or textfsm2's install).
    env = {
        **env,
        "PYTHONPATH": os.pathsep.join(p for p in (env.get("PYTHONPATH"), str(REPROS)) if p),
    }
    res = subprocess.run(
        [sys.executable, "-P", str(path), *args],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        return f"crashed: {res.stderr.strip().splitlines()[-1:]}"
    return res.stdout.strip()


def main() -> int:
    impls = available()
    missing = [name for name in IMPLS if name not in impls]
    if missing:
        print(
            f"skipping {', '.join(missing)}: needs the textfsm submodule (make refs)\n",
            file=sys.stderr,
        )
    failures = 0
    print("| Issue | " + " | ".join(impls) + " |")
    print("|---|" + "---|" * len(impls))
    for path in repros():
        repro = load_repro(path)
        cells = []
        for name, (args, env) in impls.items():
            got = observe(path, args, env)
            ok = got == repro.EXPECTED[name]
            failures += not ok
            cells.append(got if ok else f"**{got}** (expected {repro.EXPECTED[name]})")
        print(f"| #{repro.ISSUE} {repro.TITLE} | " + " | ".join(cells) + " |")
    if failures:
        print(f"\n{failures} outcomes differ from EXPECTED", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
