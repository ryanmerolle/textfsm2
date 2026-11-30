"""Runs google/textfsm's own test-suite, vendored verbatim, against textfsm2.

Source: https://github.com/google/textfsm at 7e4ed59 (tests/ and testdata/).

Two tests cover google/textfsm#151, an unreleased behaviour change that the
released textfsm 2.1.1 (and ntc-templates' reference data) contradict.
textfsm2 defaults to the released behaviour, so in the default mode those
two tests are expected to fail (strict xfail: they must fail). With
TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=1 the whole suite passes unmodified.
"""

import os

import textfsm2
import pytest

textfsm2.alias_textfsm()

import textfsm

HERE = os.path.dirname(os.path.abspath(__file__))

ISSUE_151_TESTS = frozenset((
    'testAlternationWithoutValueGroup',
    'testFilldownAlternationWithoutValueGroup',
))


@pytest.fixture(autouse=True)
def _upstream_cwd(monkeypatch):
  # clitable tests open 'testdata/...' relative to the working directory.
  monkeypatch.chdir(HERE)


# testCopy compiles upstream's index data as is, including CliTable's
# completion syntax (`sh[[ow]]`), which CPython warns may become a nested set.
# textfsm raises the same warning; it is not ours to fix in vendored code.
NESTED_SET_WARNING_TESTS = frozenset(('testCopy',))


def pytest_collection_modifyitems(config, items):
  for item in items:
    if str(item.path).startswith(HERE) and item.name in NESTED_SET_WARNING_TESTS:
      item.add_marker(pytest.mark.filterwarnings(
          'ignore:Possible nested set:FutureWarning'))
  if textfsm.TextFSM.SKIP_NONPARTICIPATING_GROUPS:
    return
  for item in items:
    if str(item.path).startswith(HERE) and item.name in ISSUE_151_TESTS:
      item.add_marker(pytest.mark.xfail(
          strict=True,
          reason='google/textfsm#151 is unreleased; textfsm2 defaults to '
          'textfsm 2.1.1 behaviour (TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=1 '
          'opts in)'))
