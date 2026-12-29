"""The upstream repros (upstream/) give the outcomes they declare.

Each repro runs in a fresh interpreter against textfsm2 (default and with
the #151 opt-out) and, when the textfsm submodule is checked out, against
textfsm main and 2.1.1, so the table in upstream/README.md stays true.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

RUN = Path(__file__).resolve().parents[1] / "upstream" / "run.py"
if not RUN.is_file():  # the sdist ships tests/ but not upstream/
    pytest.skip("needs upstream/ (a git checkout)", allow_module_level=True)
_spec = importlib.util.spec_from_file_location("upstream_run", RUN)
assert _spec is not None and _spec.loader is not None
run = importlib.util.module_from_spec(_spec)
sys.modules["upstream_run"] = run
_spec.loader.exec_module(run)

IMPLS = run.available()
CASES = [
    pytest.param(path, impl, id=f"{path.stem}-{impl}")
    for path in run.repros()
    for impl in run.IMPLS
]


@pytest.mark.parametrize(("path", "impl"), CASES)
def test_repro_outcome(path: Path, impl: str) -> None:
    if impl not in IMPLS:
        pytest.skip("needs the textfsm submodule (make refs)")
    repro = run.load_repro(path)
    args, env = IMPLS[impl]
    assert run.observe(path, args, env) == repro.EXPECTED[impl]


def test_every_repro_declares_every_impl() -> None:
    for path in run.repros():
        assert set(run.load_repro(path).EXPECTED) == set(run.IMPLS), path.name
