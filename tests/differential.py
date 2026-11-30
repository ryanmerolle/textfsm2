"""Differential testing: textfsm2 against the reference Python implementation.

The reference `parser.py` is loaded from a checkout of google/textfsm (or an
installed copy of textfsm 2.1.1) under a private module name, so both
implementations run in the same process on the same inputs. Everything
observable is compared: results, exceptions (type and message) and the FSM
state left behind.

Usage:
  python tests/differential.py --ref PATH/TO/parser.py --templates DIR \
      --inputs DIR [--skip-nonparticipating] [--cross N] [--seed S]
"""

import argparse
import glob
import importlib.util
import io
import os
import random
import re
import signal
import sys

import textfsm2 as textfsm


class Deadline(Exception):
  """The reference implementation exceeded its time budget."""


def _alarm(signum, frame):
  raise Deadline()


def load_reference(path):
  spec = importlib.util.spec_from_file_location('textfsm_reference', path)
  if spec is None or spec.loader is None:
    raise ImportError(f'cannot load the reference parser from {path}')
  module = importlib.util.module_from_spec(spec)

  spec.loader.exec_module(module)
  return module


def outcome(fn, *args, **kwargs):
  try:
    return ('ok', fn(*args, **kwargs))
  except Deadline:
    raise
  except Exception as exc:  # noqa: BLE001 - any exception is an outcome
    return ('raise', type(exc).__name__, str(exc))


def snapshot(fsm):
  """Observable FSM state after parsing."""
  values = [(v.name, v.value, [o.name for o in v.options]) for v in fsm.values]
  return (
    fsm._cur_state_name,
    [str(r) for r in fsm._cur_state],
    values,
    fsm._result,
  )


def run_one(module, template_text, inputs, scenario, skip):
  """Builds an FSM and runs a scenario; returns a comparable transcript."""
  log: list[tuple] = []
  created = outcome(module.TextFSM, io.StringIO(template_text))

  if created[0] != 'ok':
    return [created]
  fsm = created[1]
  if skip is not None:
    fsm.SKIP_NONPARTICIPATING_GROUPS = skip
  log.append(('header', fsm.header))
  log.append(('keys', fsm.GetValuesByAttrib('Key')))
  for i, text in enumerate(inputs):
    if scenario == 'parse':
      fsm.Reset()
      log.append(outcome(fsm.ParseText, text))
    elif scenario == 'dicts':
      fsm.Reset()
      log.append(outcome(fsm.ParseTextToDicts, text))
    elif scenario == 'chunked':
      # No Reset between calls; feed in two halves with eof=False first.
      lines = text.splitlines(True)
      half = len(lines) // 2
      log.append(outcome(fsm.ParseText, ''.join(lines[:half]), eof=False))
      log.append(outcome(fsm.ParseText, ''.join(lines[half:])))
    if scenario == 'state':
      fsm.Reset()
      log.append(outcome(fsm.ParseText, text, eof=i % 2 == 0))
      log.append(outcome(snapshot, fsm))
  log.append(outcome(str, fsm))
  return log


NON_ASCII = ['é', ' ', ' ', 'İ', 'K', '²', '́', '　', ' ', '\x1f', 'ß', '一']


def mutate_text(rng, text):
  chars = list(text)
  for _ in range(max(1, len(chars) // 200)):
    pos = rng.randrange(len(chars) + 1)
    chars.insert(pos, rng.choice(NON_ASCII))
  return ''.join(chars)


def known_divergence(template):
  """Differences between textfsm 2.1.1 and its development branch.

  textfsm2 follows the development branch's bug fixes (google/textfsm#149:
  Value names containing a backslash are rejected with TextFSMTemplateError;
  2.1.1 fed them to re.sub and raised re.error or built a mangled template).
  """
  for line in template.split('\n'):
    if line.startswith('Value '):
      tokens = line.split(' ')
      name = (
        tokens[2]
        if len(tokens) > 3 and not tokens[2].startswith('(')
        else (tokens[1] if len(tokens) > 1 else '')
      )
      if '\\' in name:
        return True
  return False


def mutate_template(rng, text):
  lines = text.split('\n')
  op = rng.randrange(6)
  i = rng.randrange(len(lines))
  if op == 0:
    del lines[i]
  elif op == 1:
    lines.insert(
      i,
      rng.choice(
        ['', '#', 'Start', ' ^x', 'Value X (y)', 'EOF', '\t^$$ -> End'],
      ),
    )
  elif op == 2 and lines[i]:
    j = rng.randrange(len(lines[i]))
    lines[i] = (
      lines[i][:j] + rng.choice('()[]{}$\\-> .^|?*+,"') + lines[i][j + 1 :]
    )
  elif op == 3 and lines[i]:
    j = rng.randrange(len(lines[i]))
    lines[i] = lines[i][:j] + lines[i][j + 1 :]
  elif op == 4:
    lines[i] = lines[i].replace(
      'Next',
      rng.choice(['Continue', 'Error', 'Next.Clear', 'Record', 'Clearall']),
    )
  else:
    lines[i] = lines[i].replace(
      'Filldown',
      rng.choice(['Fillup', 'List', 'Required', 'Key', 'Filldown,List']),
    )
  return '\n'.join(lines)


def main(argv=None):
  ap = argparse.ArgumentParser()
  ap.add_argument('--ref', required=True)
  ap.add_argument('--templates', required=True)
  ap.add_argument('--inputs', required=True)
  ap.add_argument('--skip-nonparticipating', action='store_true')
  ap.add_argument('--cross', type=int, default=3)
  ap.add_argument('--fuzz', type=int, default=2)
  ap.add_argument('--seed', type=int, default=0)
  ap.add_argument('--limit', type=int, default=0)
  ap.add_argument(
    '--allow-known',
    action='store_true',
    help='ignore documented 2.1.1 -> development-branch fixes',
  )
  ap.add_argument(
    '--budget',
    type=float,
    default=5.0,
    help='seconds allowed for the reference per combination',
  )
  args = ap.parse_args(argv)

  ref = load_reference(args.ref)
  rng = random.Random(args.seed)
  skip = True if args.skip_nonparticipating else None

  raws = sorted(glob.glob(os.path.join(args.inputs, '*', '*', '*.raw')))
  raw_text = {}
  for r in raws:
    with open(r, encoding='utf-8') as f:
      raw_text[r] = f.read()
  by_template = {}
  for r in raws:
    by_template.setdefault(os.path.basename(os.path.dirname(r)), []).append(r)

  templates = sorted(glob.glob(os.path.join(args.templates, '*.textfsm')))
  if args.limit:
    templates = templates[: args.limit]
  checked = failures = timeouts = known = 0
  for path in templates:
    with open(path, encoding='utf-8') as f:
      tpl = f.read()
    name = os.path.basename(path)[: -len('.textfsm')]
    own = [
      raw_text[r]
      for r in raws
      if name.endswith(os.path.basename(os.path.dirname(r)))
    ]
    own = own or [raw_text[r] for r in rng.sample(raws, 1)]
    cross = [raw_text[r] for r in rng.sample(raws, args.cross)]
    inputs = own[:3] + cross + [mutate_text(rng, t) for t in own[:2]]
    # A variant without 'Error' actions so foreign input exercises deeper
    # state-machine paths instead of aborting on the first unknown line.
    no_error = re.sub(r'(?m)^(\s+\^.*?)\s->\s*Error.*$', r'\1', tpl)
    variants = [tpl, no_error] + [
      mutate_template(rng, tpl) for _ in range(args.fuzz)
    ]
    for vi, variant in enumerate(variants):
      for scenario in ('parse', 'dicts', 'chunked', 'state'):
        # Some templates backtrack catastrophically in CPython's re on
        # foreign input (e.g. '^(\\s*-*)*\\s*$'); the reference would take
        # minutes, so such combinations are skipped (sre checks signals).
        signal.signal(signal.SIGALRM, _alarm)
        signal.setitimer(signal.ITIMER_REAL, args.budget)
        try:
          a = run_one(ref, variant, inputs, scenario, skip)
        except Deadline:
          timeouts += 1
          continue
        finally:
          signal.setitimer(signal.ITIMER_REAL, 0)
        b = run_one(textfsm, variant, inputs, scenario, skip)
        checked += 1
        if a != b and args.allow_known and known_divergence(variant):
          known += 1
          continue
        if a != b:
          failures += 1
          print(f'MISMATCH {path} variant={vi} scenario={scenario}')
          for x, y in zip(a, b):
            if x != y:
              print('  ref :', repr(x)[:400])
              print('  rust:', repr(y)[:400])
              break
          if len(a) != len(b):
            print('  transcript lengths differ', len(a), len(b))
          if failures > 20:
            print('too many failures')
            return 1
  print(
    f'checked {checked} template/scenario combinations, {failures} '
    f'mismatches, {known} known divergences, {timeouts} skipped (reference '
    'over budget)',
  )
  return 1 if failures else 0


if __name__ == '__main__':
  sys.exit(main())
