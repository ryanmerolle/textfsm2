"""Prepare a release: bump the version, record its impact, refresh the docs.

  uv run --no-sync python scripts/release.py 0.2.0      # or: make release VERSION=0.2.0

On a clean checkout of main, this:

1. sets the version in Cargo.toml (pyproject.toml reads it from there) and
   Cargo.lock;
2. measures coverage and ntc-templates speed against the previous release
   tag (`scripts/impact.py`), on this machine and with release builds;
3. refreshes the benchmark numbers and charts in README.md and docs/
   (`scripts/bench/update_docs.py`);
4. renames the `## Unreleased` section of CHANGELOG.md to the new version and
   adds the impact tables to it;
5. adds the version to the top of the version dropdown in the bug report
   issue template;
6. runs the benchmark gate on those measurements (`scripts/bench/gate.py`)
   and records them in `scripts/bench/results/`; a failing gate stops the
   release unless `--no-gate` is given;
7. commits all of that on a `release/vX.Y.Z` branch.

Push the branch and merge its pull request; then tag its merge commit (not
main's head, which may have moved on):

  sha=$(gh pr list --head release/vX.Y.Z --state merged \\
        --json mergeCommit --jq '.[0].mergeCommit.oid')
  git fetch origin && git tag vX.Y.Z "$sha" && git push origin vX.Y.Z

The tag runs .github/workflows/release.yaml, which builds, tests and
publishes the wheels, creates the GitHub release from the CHANGELOG section
and deploys the docs.

Needs the reference submodules (`make refs`) and, for Rust coverage,
cargo-llvm-cov with llvm-tools.
"""

import argparse
import re
import subprocess
import sys
import textwrap
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "bench"))

import gate
import impact

ROOT = impact.ROOT
CHANGELOG = ROOT / "CHANGELOG.md"
CARGO_TOML = ROOT / "Cargo.toml"
BUG_TEMPLATE = ROOT / ".github" / "ISSUE_TEMPLATE" / "1-bug.yaml"
UNRELEASED = "## Unreleased"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+((a|b|rc)\d+)?$")
# Files `prepare` may edit (update_docs.py writes the README, docs and
# charts). They are restored if preparing the release fails.
TOUCHED_FILES = (
    CARGO_TOML,
    ROOT / "Cargo.lock",
    CHANGELOG,
    BUG_TEMPLATE,
    ROOT / "README.md",
    ROOT / "docs" / "index.md",
    ROOT / "docs" / "reference" / "benchmarks.md",
    ROOT / "docs" / "assets" / "benchmark-ntc-light.svg",
    ROOT / "docs" / "assets" / "benchmark-ntc-dark.svg",
)


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()


def _fail(msg: str) -> NoReturn:
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def previous_tag() -> str | None:
    tags = _git("tag", "--list", "v*", "--sort=-v:refname").splitlines()
    return tags[0] if tags else None


def set_cargo_version(version: str) -> None:
    text = CARGO_TOML.read_text(encoding="utf-8")
    new, count = re.subn(
        r'(?m)^(\[package\]\n(?:[^\[\n].*\n)*?version = ")[^"]+(")',
        rf"\g<1>{version}\g<2>",
        text,
        count=1,
    )
    if count != 1:
        _fail("could not find the [package] version in Cargo.toml")
    CARGO_TOML.write_text(new, encoding="utf-8")
    # Any cargo command rewrites the root package's version in Cargo.lock.
    subprocess.run(
        ["cargo", "metadata", "-q", "--format-version", "1", "--offline"],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        check=True,
    )


def add_template_version(version: str) -> None:
    """Add the version at the top of the bug report's version dropdown.

    Edits the text rather than round-tripping the YAML, which would drop the
    comments and formatting.
    """
    text = BUG_TEMPLATE.read_text(encoding="utf-8")
    # The `options:` list of the dropdown with `id: version`, up to its first
    # entry; group 2 is that entry's indentation.
    options = re.search(
        r"(?m)^\s*id: version\n(?:.*\n)*?(\s*)options:\n(\s*)- ",
        text,
    )
    if options is None:
        _fail(f"could not find the version options in {BUG_TEMPLATE.name}")
    indent, insert_at = options.group(2), options.start(2)
    # The entries are the consecutive `- ...` lines at that indentation.
    block = re.match(rf"(?:{indent}- .*\n)+", text[insert_at:])
    entries = re.findall(r"- (.*)", block.group() if block else "")
    if version in entries:
        return
    BUG_TEMPLATE.write_text(
        f"{text[:insert_at]}{indent}- {version}\n{text[insert_at:]}",
        encoding="utf-8",
    )


def unreleased_section(text: str) -> tuple[int, int, str]:
    """Start and end offsets, and the notes, of the `## Unreleased` section."""
    heading = re.search(rf"(?m)^{re.escape(UNRELEASED)}[ \t]*$", text)
    if heading is None:
        _fail(f'CHANGELOG.md has no "{UNRELEASED}" section')
    nxt = re.search(r"(?m)^## ", text[heading.end() :])
    end = len(text) if nxt is None else heading.end() + nxt.start()
    notes = text[heading.end() : end].strip()
    if not notes:
        _fail(f'the "{UNRELEASED}" section of CHANGELOG.md is empty')
    return heading.start(), end, notes


def update_changelog(version: str, impact_md: str, base_label: str | None) -> None:
    text = CHANGELOG.read_text(encoding="utf-8")
    start, end, notes = unreleased_section(text)
    date = datetime.now(UTC).date().isoformat()
    compared = (
        f"Compared with {base_label}, measured with release builds"
        if base_label
        else "Measured with release builds"
    )
    # The README and docs are refreshed by a separate update_docs.py run, so
    # say which run these numbers are from: they differ by run-to-run noise.
    compared += (
        " in the benchmark gate run recorded in `scripts/bench/results/`. The "
        "README and docs numbers come from a separate `scripts/bench/update_docs.py` "
        "run, so they can differ slightly."
    )
    # One paragraph, wrapped like the rest of CHANGELOG.md (rumdl MD013).
    compared = textwrap.fill(compared, width=80, break_long_words=False, break_on_hyphens=False)
    section = (
        f"{UNRELEASED}\n\n"
        f"## {version} - {date}\n\n"
        f"{notes}\n\n"
        f"### Impact\n\n{compared}\n\n{impact_md.strip()}\n\n"
    )
    CHANGELOG.write_text(
        (text[:start] + section + text[end:]).rstrip() + "\n",
        encoding="utf-8",
    )


def measure(base_ref: str | None, *, rounds: int) -> tuple[dict, dict | None, dict]:
    """Coverage of head and base, and ntc-templates timings of both."""
    head_cov = impact.measure_coverage(ROOT, "head")
    if not base_ref:
        perf = impact.measure_perf(
            base_src=None,
            head_src=ROOT,
            upstream_spec="textfsm==2.1.1",
            rounds=rounds,
        )
        return head_cov, None, perf
    base_tree = impact.WORK / "base-tree"
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(base_tree)],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    _git("worktree", "add", "--detach", str(base_tree), base_ref)
    try:
        base_cov = impact.measure_coverage(base_tree, "base")
        perf = impact.measure_perf(
            base_src=base_tree,
            head_src=ROOT,
            upstream_spec="textfsm==2.1.1",
            rounds=rounds,
        )
    finally:
        _git("worktree", "remove", "--force", str(base_tree))
    return head_cov, base_cov, perf


def run_gate(perf: dict, version: str, base_ref: str | None, *, enforce: bool) -> Path:
    """Judge the release's measurements and record them; returns the record."""
    checks = gate.evaluate(perf, tolerance_pct=gate.DEFAULT_TOLERANCE_PCT)
    passed = gate.report(checks, perf)
    path = gate.record(
        perf,
        checks,
        label=f"v{version}",
        base_label=base_ref,
        machine=gate.machine_slug(),
    )
    if not passed and enforce:
        _fail("the benchmark gate failed (see above); --no-gate to release anyway")
    return path


def prepare(version: str, base_ref: str | None, *, rounds: int, enforce_gate: bool) -> list[Path]:
    """Bump the version, measure, refresh the docs, write the changelog.

    Returns the new files it wrote (the benchmark record).
    """
    set_cargo_version(version)
    head_cov, base_cov, perf = measure(base_ref, rounds=rounds)
    result = run_gate(perf, version, base_ref, enforce=enforce_gate)
    impact_md = impact.render(
        head_cov=head_cov,
        base_cov=base_cov,
        perf=perf,
        base_label=base_ref.removeprefix("v") if base_ref else "previous",
        head_label=version,
        heading="###",
    )
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "bench" / "update_docs.py")],
        cwd=ROOT,
        check=True,
    )
    update_changelog(version, impact_md, base_ref)
    add_template_version(version)
    subprocess.run(
        [impact._tool("rumdl"), "check", "--fix", "CHANGELOG.md"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    return [result, result.with_suffix(".md")]


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("version", help="new version, e.g. 0.2.0")
    ap.add_argument(
        "--base",
        default=None,
        help="git ref to compare against (default: the latest v* tag)",
    )
    ap.add_argument("--rounds", type=int, default=5, help="perf rounds")
    ap.add_argument(
        "--no-gate",
        action="store_true",
        help="record the benchmark gate but release even if it fails",
    )
    ap.add_argument(
        "--allow-dirty",
        action="store_true",
        help="skip the clean-tree and branch checks (for trying it out)",
    )
    return ap.parse_args(argv)


def _validate_preconditions(version: str, *, allow_dirty: bool) -> None:
    if not VERSION_RE.match(version):
        _fail(f"{version!r} is not a version like 1.2.3 or 1.2.3rc1")
    if _git("tag", "--list", f"v{version}"):
        _fail(f"tag v{version} already exists")
    if not allow_dirty:
        # Also catches submodules checked out at another commit than the pin.
        if _git("status", "--porcelain", "--untracked-files=no"):
            _fail("the working tree has uncommitted changes")
        if _git("branch", "--show-current") != "main":
            _fail("run this on main")
    if not impact.NTC_READY:
        _fail("needs the ntc-templates submodule: run `make refs`")
    unreleased_section(CHANGELOG.read_text(encoding="utf-8"))  # fail fast


def _prepare_with_rollback(
    version: str,
    base_ref: str | None,
    *,
    rounds: int,
    enforce_gate: bool,
) -> list[Path]:
    # Never leave main half-released: restore every edited file on failure.
    snapshot = {path: path.read_bytes() for path in TOUCHED_FILES if path.is_file()}
    results_before = set(gate.RESULTS.glob("*"))
    try:
        return prepare(version, base_ref, rounds=rounds, enforce_gate=enforce_gate)
    except BaseException:
        for path, data in snapshot.items():
            path.write_bytes(data)
        for path in set(gate.RESULTS.glob("*")) - results_before:
            path.unlink()
        print(
            "\nerror: preparing the release failed; restored the edited files.",
            file=sys.stderr,
        )
        raise


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    version = args.version.removeprefix("v")
    _validate_preconditions(version, allow_dirty=args.allow_dirty)

    base_ref = args.base or previous_tag()
    print(f"Preparing v{version} (compared with {base_ref or 'nothing'})")
    new_files = _prepare_with_rollback(
        version,
        base_ref,
        rounds=args.rounds,
        enforce_gate=not args.no_gate,
    )

    if args.allow_dirty:
        print("\n--allow-dirty: left the changes uncommitted.")
        return
    branch = f"release/v{version}"
    _git("switch", "-c", branch)
    _git("add", *(str(path) for path in (*TOUCHED_FILES, *new_files)))
    _git("commit", "-m", f"Release v{version}")
    print(
        f"\nCommitted the release on {branch}. Next:\n\n"
        f"  git push -u origin {branch}\n"
        f"  gh pr create --fill\n\n"
        "Optionally, dry-run the release workflow on the branch (builds and tests\n"
        "every wheel, publishes nothing):\n\n"
        f"  gh workflow run release.yaml --ref {branch}\n\n"
        "After the pull request is merged, tag its merge commit:\n\n"
        f"  sha=$(gh pr list --head {branch} --state merged --json mergeCommit "
        "--jq '.[0].mergeCommit.oid')\n"
        f'  git fetch origin && git tag v{version} "$sha" && git push origin v{version}\n'
    )


if __name__ == "__main__":
    main()
