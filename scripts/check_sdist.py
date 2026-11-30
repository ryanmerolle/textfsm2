"""Check the contents of a built sdist: what must be in it is, nothing else is.

  python scripts/check_sdist.py dist/textfsm2-0.1.0.tar.gz

The sdist is what people (and distributions) build textfsm2 from, so it has
to be the build that was tested: the lockfile, the cargo config and every
source file. It also ships the tests, so packagers can run them. What goes in
is an allowlist, `include` in Cargo.toml's [package] (maturin adds python/,
pyproject.toml, the README and the license files itself), so repository
tooling stays out without being named; this script checks the result.

Checks:

1. Top-level entries are exactly ALLOWED_TOP, which mirrors Cargo.toml's
   `include` (plus what maturin adds): when one changes, change the other.
2. REQUIRED files are present.
3. Every git-tracked file under src/ and python/ is present (when run in a
   git checkout).
4. No build output or OS litter (.so, .pyd, macOS ._* files...).
5. PKG-INFO's version is Cargo.toml's.

Run by `make sdist`, CI's `sdist` job and the release workflow. Standard
library only.
"""

import argparse
import re
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Everything the sdist may hold at its top level.
ALLOWED_TOP = {
    ".cargo",  # config.toml: build settings every build must see
    "CHANGELOG.md",
    "Cargo.lock",
    "Cargo.toml",
    "LICENSE",
    "NOTICE",
    "PKG-INFO",
    "README.md",
    "SECURITY.md",
    "pyproject.toml",
    "python",
    "src",
    "tests",
}

REQUIRED = (
    "PKG-INFO",
    "pyproject.toml",
    "Cargo.toml",
    # Without it, a source build resolves dependencies anew: not the build
    # that was tested.
    "Cargo.lock",
    # Without it, a source build silently loses any build flags set there.
    ".cargo/config.toml",
    "LICENSE",
    "NOTICE",
    "README.md",
    "src/lib.rs",
    "python/textfsm2/__init__.py",
    "python/textfsm2/_core.pyi",
    "python/textfsm2/py.typed",
)

# Build output and OS litter, anywhere in the tree.
FORBIDDEN = re.compile(
    r"(\.(so|pyd|dylib|dll|profraw|profdata|pyc)$|(^|/)\._|(^|/)\.DS_Store$"
    r"|(^|/)__pycache__/)"
)


def cargo_version() -> str:
    with (ROOT / "Cargo.toml").open("rb") as f:
        return tomllib.load(f)["package"]["version"]


def tracked_sources() -> list[str] | None:
    """Git-tracked files under src/ and python/, or None outside a checkout."""
    res = subprocess.run(
        ["git", "ls-files", "src", "python"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    return res.stdout.split() if res.returncode == 0 else None


def check(sdist: Path) -> list[str]:
    """Problems found in the sdist (empty when it is fine)."""
    with tarfile.open(sdist) as tar:
        members = [m for m in tar.getmembers() if m.isfile()]
        root = members[0].name.split("/", 1)[0] if members else ""
        files = {m.name.split("/", 1)[1] for m in members if "/" in m.name}
        pkg_info = tar.extractfile(f"{root}/PKG-INFO") if root else None
        info = pkg_info.read().decode("utf-8") if pkg_info else ""

    problems: list[str] = []
    top = {f.split("/", 1)[0] for f in files}
    for name in sorted(top - ALLOWED_TOP):
        problems.append(
            f"unexpected top-level entry {name!r}: remove it from `include` in "
            "Cargo.toml, or add it to ALLOWED_TOP in scripts/check_sdist.py"
        )
    problems += [f"missing {name}" for name in REQUIRED if name not in files]
    sources = tracked_sources()
    if sources is not None:
        problems += [f"missing tracked source {s}" for s in sources if s not in files]
    problems += [f"build output or OS litter: {f}" for f in sorted(files) if FORBIDDEN.search(f)]

    match = re.search(r"^Version: (.+)$", info, re.MULTILINE)
    packaged = match.group(1).strip() if match else None
    if packaged != cargo_version():
        problems.append(f"PKG-INFO says {packaged}, Cargo.toml says {cargo_version()}")
    expected_root = f"textfsm2-{cargo_version()}"
    if root != expected_root:
        problems.append(f"top directory is {root!r}, expected {expected_root!r}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("sdist", type=Path, nargs="+")
    args = ap.parse_args(argv)
    failed = False
    for sdist in args.sdist:
        problems = check(sdist)
        if problems:
            failed = True
            print(f"{sdist}:", file=sys.stderr)
            for p in problems:
                print(f"  {p}", file=sys.stderr)
        else:
            print(f"{sdist}: ok")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
