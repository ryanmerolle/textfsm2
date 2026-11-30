"""The Rust runtime must agree with the reference Python code paths.

parser.py keeps the original pure-Python implementation for the cases the
Rust core does not handle (custom option classes, overridden hooks). These
tests force each path on the same templates and inputs, so every template in
ntc-templates (when the checkout is present) checks Rust against the
reference implementation, including state handover between the two.
"""

import glob
import io
import os

import pytest

import textfsm2 as textfsm

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NTC = os.path.join(ROOT, 'ntc-templates')


class PythonRun(textfsm.TextFSM):
  """Native template compilation, Python FSM execution."""

  def _CheckLine(self, line):
    return super()._CheckLine(line)


class ReferenceOptions(textfsm.TextFSMOptions):
  """Any non-builtin options class selects the pure-Python implementation."""


def build(kind, template):
  f = io.StringIO(template)
  if kind == 'python-run':
    return PythonRun(f)
  if kind == 'reference':
    return textfsm.TextFSM(f, options_class=ReferenceOptions)
  return textfsm.TextFSM(f)


def outcome(fn):
  try:
    return ('ok', fn())
  except Exception as exc:  # noqa: BLE001 - any exception is an outcome
    return ('raise', type(exc).__name__, str(exc))


def transcript(kind, template, text):
  created = outcome(lambda: build(kind, template))
  if created[0] != 'ok':
    return [created]
  fsm = created[1]
  log = [outcome(lambda: fsm.ParseText(text))]
  log.append(outcome(lambda: fsm._cur_state_name))
  fsm.Reset()
  log.append(outcome(lambda: fsm.ParseTextToDicts(text)))
  # Chunked parse with the object model built between the two halves.
  fsm.Reset()
  lines = text.splitlines(True)
  half = len(lines) // 2
  log.append(outcome(lambda: fsm.ParseText(''.join(lines[:half]), eof=False)))
  log.append(outcome(lambda: [(v.name, v.value) for v in fsm.values]))
  log.append(outcome(lambda: fsm.ParseText(''.join(lines[half:]))))
  log.append(outcome(lambda: [str(r) for r in fsm._cur_state]))
  return log


def ntc_cases():
  if not os.path.isdir(NTC):
    return []
  cases = []
  for raw in sorted(glob.glob(os.path.join(NTC, 'tests', '*', '*', '*.raw'))):
    command_dir = os.path.basename(os.path.dirname(raw))
    platform = os.path.basename(os.path.dirname(os.path.dirname(raw)))
    tpl = os.path.join(
      NTC,
      'ntc_templates',
      'templates',
      f'{platform}_{command_dir}.textfsm',
    )
    if os.path.exists(tpl):
      marks = [pytest.mark.slow] if os.path.basename(tpl) in SLOW else []
      cases.append(
        pytest.param(tpl, raw, id=os.path.basename(raw), marks=marks),
      )
  return cases


# Templates whose regexes backtrack exponentially in CPython's re (textfsm
# itself needs seconds per parse), which makes the Python reference paths
# slow. Deselected by default; `pytest -m ''` (and CI) runs them.
SLOW = frozenset(('cisco_s300_show_vlan.textfsm',))

CASES = ntc_cases()


@pytest.mark.skipif(not CASES, reason='ntc-templates checkout not present')
@pytest.mark.parametrize('tpl,raw', CASES)
def test_native_matches_python_paths(tpl, raw):
  with open(tpl, encoding='utf-8') as f:
    template = f.read()
  with open(raw, encoding='utf-8') as f:
    text = f.read()
  native = transcript('native', template, text)
  assert native == transcript('python-run', template, text)
  assert native == transcript('reference', template, text)


SMALL = [
  # (template, text)
  (
    (
      'Value Filldown,Required A (\\d+)\nValue List B (\\w+)\nValue Fillup C (x\\S*)\n\n'
      'Start\n  ^A ${A}\n  ^B ${B} -> Continue\n  ^.*${C} -> Record\n'
    ),
    'A 1\nB one\nB two xa\nA 2\nB three\nxb\n',
  ),
  (
    (
      'Value Key K (\\S+)\nValue V (.*)\n\nStart\n  ^${K}=${V} -> Record\n'
      '  ^END -> End\n'
    ),
    'a=1\nb=\nEND\nc=3\n',
  ),
  ('Value X (a|)\n\nStart\n  ^(${X}b)* -> Record\n', 'abab\nb\n\nab\n'),
  (
    (
      'Value List L ((?P<n>\\w+):(?P<v>\\d+))\n\nStart\n  ^${L} -> Continue\n'
      '  ^done -> Record\n'
    ),
    'a:1\nb:2\ndone\nc:3\n',
  ),
  ('Value A (\\w+)\n\nStart\n  ^${A} -> Error "bad line"\n', 'boom\n'),
  (
    'Value A (\\S+)\nValue B (\\S+)\n\nStart\n  ^${A}|${B}x -> Record\n',
    'p\nqx\n',
  ),
  (
    'Value A (café|\\w+)\n\nStart\n  ^${A}\\b -> Record\n',
    'café ²x\nnaïve\nplain\n',
  ),
  (
    'Value A ((?i:\\u212a|\\u017f|\\u0130|\\u0131))\n\nStart\n  ^${A} -> Record\n',
    'k\nK\ns\nS\ni\nI\n\u212a\n\u017f\n\u0130\n\u0131\n',
  ),
  (
    'Value A ((?i:\u0130|\u0131))\n\nStart\n  ^${A} -> Record\n',
    'i\nI\n\u0130\n\u0131\n',
  ),
  (
    'Value A ([^\\u00e9])\nValue B ([\\x20-\\u00ff]+)\n\n'
    'Start\n  ^${A} ${B} -> Record\n',
    'a café\né ok\n',
  ),
  (
    'Value A ((?a:(?u:\\w+)))\nValue B ((?a:(?u:\\d+)))\n'
    'Value C ((?a:(?u:\\s)))\nValue D ((?a:(?u:\\b\\w+\\b)))\n\n'
    'Start\n  ^${A} ${B}${C}${D} -> Record\n',
    'café ١\x1fnaïve\na 1\xa0plain\n',
  ),
]


@pytest.mark.parametrize('skip', [False, True])
@pytest.mark.parametrize('template,text', SMALL)
def test_small_templates_all_paths(template, text, skip, monkeypatch):
  monkeypatch.setattr(textfsm.TextFSM, 'SKIP_NONPARTICIPATING_GROUPS', skip)
  native = transcript('native', template, text)
  assert native == transcript('python-run', template, text)
  assert native == transcript('reference', template, text)
