"""Differential testing: textfsm2 against the reference Python implementation.

The reference `parser.py` is loaded from a checkout of google/textfsm (or an
installed copy of textfsm 2.1.1) under a private module name, so both
implementations run in the same process on the same inputs. Everything
observable is compared: results, exceptions (type and message) and the FSM
state left behind.

Usage:
  python tests/differential.py --ref PATH/TO/parser.py --templates DIR \
      --inputs DIR [--skip-nonparticipating | --keep-nonparticipating]
      [--cross N] [--seed S] [--jobs N]

google/textfsm#151: textfsm2 follows textfsm 2.1.2 by default (a Value whose
group did not take part in the match is left unchanged).
--skip-nonparticipating sets that explicitly; --keep-nonparticipating
gives textfsm 2.1.1's behaviour (None is assigned), for comparing against
2.1.1.

Templates are checked independently, each with its own random inputs seeded
from --seed and the template's name, so --jobs N (worker processes; 0 = one
per CPU) checks exactly the same combinations as a serial run.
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
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

import textfsm2 as textfsm


class Deadline(Exception):
    """The reference implementation exceeded its time budget."""


def _alarm(signum, frame):
    raise Deadline()


def load_reference(path):
    spec = importlib.util.spec_from_file_location("textfsm_reference", path)
    if spec is None or spec.loader is None:
        msg = f"cannot load the reference parser from {path}"
        raise ImportError(msg)
    module = importlib.util.module_from_spec(spec)

    spec.loader.exec_module(module)
    return module


def outcome(fn, *args, **kwargs):
    try:
        return ("ok", fn(*args, **kwargs))
    except Deadline:
        raise
    except Exception as exc:  # noqa: BLE001 - any exception is an outcome
        return ("raise", type(exc).__name__, str(exc))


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

    if created[0] != "ok":
        return [created]
    fsm = created[1]
    if skip is not None:
        fsm.SKIP_NONPARTICIPATING_GROUPS = skip
    log.append(("header", fsm.header))
    log.append(("keys", fsm.GetValuesByAttrib("Key")))
    for i, text in enumerate(inputs):
        if scenario == "parse":
            fsm.Reset()
            log.append(outcome(fsm.ParseText, text))
        elif scenario == "dicts":
            fsm.Reset()
            log.append(outcome(fsm.ParseTextToDicts, text))
        elif scenario == "chunked":
            # No Reset between calls; feed in two halves with eof=False first.
            lines = text.splitlines(keepends=True)
            half = len(lines) // 2
            log.append(outcome(fsm.ParseText, "".join(lines[:half]), eof=False))
            log.append(outcome(fsm.ParseText, "".join(lines[half:])))
        if scenario == "state":
            fsm.Reset()
            log.append(outcome(fsm.ParseText, text, eof=i % 2 == 0))
            log.append(outcome(snapshot, fsm))
    log.append(outcome(str, fsm))
    return log


NON_ASCII = ["é", " ", "", "İ", "K", "²", "́", "　", " ", "\x1f", "ß", "一"]


def mutate_text(rng, text):
    chars = list(text)
    for _ in range(max(1, len(chars) // 200)):
        pos = rng.randrange(len(chars) + 1)
        chars.insert(pos, rng.choice(NON_ASCII))
    return "".join(chars)


def known_divergence(template):
    """Differences between textfsm 2.1.1 and its development branch.

    textfsm2 follows the development branch's bug fixes, released in textfsm
    2.1.2:

    - google/textfsm#149: Value names containing a backslash are rejected with
      TextFSMTemplateError; 2.1.1 fed them to re.sub and raised re.error or
      built a mangled template.
    - google/textfsm#154: a Value regex ending in an escaped backslash, such
      as `(boo\\\\)`, is accepted; 2.1.1 saw the backslash before the closing
      parenthesis and raised TextFSMTemplateError.
    """
    for line in template.split("\n"):
        if line.startswith("Value "):
            tokens = line.split(" ")
            has_options = len(tokens) > 3 and not tokens[2].startswith("(")
            name = tokens[2] if has_options else (tokens[1] if len(tokens) > 1 else "")
            if "\\" in name:
                return True
            regex = " ".join(tokens[3:] if has_options else tokens[2:])
            body = regex[:-1]
            backslashes = len(body) - len(body.rstrip("\\"))
            if regex.endswith(")") and backslashes and backslashes % 2 == 0:
                return True
    return False


def mutate_template(rng, text):
    lines = text.split("\n")
    op = rng.randrange(6)
    i = rng.randrange(len(lines))
    if op == 0:
        del lines[i]
    elif op == 1:
        lines.insert(
            i,
            rng.choice(
                ["", "#", "Start", " ^x", "Value X (y)", "EOF", "\t^$$ -> End"],
            ),
        )
    elif op == 2 and lines[i]:
        j = rng.randrange(len(lines[i]))
        lines[i] = lines[i][:j] + rng.choice('()[]{}$\\-> .^|?*+,"') + lines[i][j + 1 :]
    elif op == 3 and lines[i]:
        j = rng.randrange(len(lines[i]))
        lines[i] = lines[i][:j] + lines[i][j + 1 :]
    elif op == 4:
        lines[i] = lines[i].replace(
            "Next",
            rng.choice(["Continue", "Error", "Next.Clear", "Record", "Clearall"]),
        )
    else:
        lines[i] = lines[i].replace(
            "Filldown",
            rng.choice(["Fillup", "List", "Required", "Key", "Filldown,List"]),
        )
    return "\n".join(lines)


# Set once per process by _setup(): the reference module and the raw inputs.
_STATE: dict = {}


def _setup(args):
    raws = sorted(glob.glob(os.path.join(args.inputs, "*", "*", "*.raw")))
    raw_text = {}
    for r in raws:
        with open(r, encoding="utf-8") as f:
            raw_text[r] = f.read()
    _STATE.update(
        args=args,
        ref=load_reference(args.ref),
        raws=raws,
        raw_text=raw_text,
        skip=(
            True if args.skip_nonparticipating else False if args.keep_nonparticipating else None
        ),
    )


def cases_for(path):
    """The template variants and inputs checked for one template.

    The random choices depend only on --seed and the template's name, never on
    which templates were checked before it (or in which process).
    """
    args, raws, raw_text = _STATE["args"], _STATE["raws"], _STATE["raw_text"]
    with open(path, encoding="utf-8") as f:
        tpl = f.read()
    name = os.path.basename(path)[: -len(".textfsm")]
    rng = random.Random(f"{args.seed}:{name}")
    own = [raw_text[r] for r in raws if name.endswith(os.path.basename(os.path.dirname(r)))]
    own = own or [raw_text[r] for r in rng.sample(raws, 1)]
    cross = [raw_text[r] for r in rng.sample(raws, args.cross)]
    inputs = own[:3] + cross + [mutate_text(rng, t) for t in own[:2]]
    # A variant without 'Error' actions so foreign input exercises deeper
    # state-machine paths instead of aborting on the first unknown line.
    no_error = re.sub(r"(?m)^(\s+\^.*?)\s->\s*Error.*$", r"\1", tpl)
    variants = [tpl, no_error] + [mutate_template(rng, tpl) for _ in range(args.fuzz)]
    return variants, inputs


@dataclass
class Result:
    """What checking one template found."""

    checked: int = 0
    failures: int = 0
    known: int = 0
    timeouts: int = 0
    report: list[str] = field(default_factory=list)


def check_template(path):
    """Run every variant and scenario of one template on both implementations."""
    args, ref, skip = _STATE["args"], _STATE["ref"], _STATE["skip"]
    variants, inputs = cases_for(path)
    result = Result()
    for vi, variant in enumerate(variants):
        for scenario in ("parse", "dicts", "chunked", "state"):
            # Some templates backtrack catastrophically in CPython's re on
            # foreign input (e.g. '^(\\s*-*)*\\s*$'); the reference would take
            # minutes, so such combinations are skipped (sre checks signals).
            # The budget is this process's CPU time (ITIMER_PROF), not wall
            # time, so busy parallel workers or a loaded runner do not push a
            # combination over it: the same ones are skipped with any --jobs.
            signal.signal(signal.SIGPROF, _alarm)
            signal.setitimer(signal.ITIMER_PROF, args.budget)
            try:
                a = run_one(ref, variant, inputs, scenario, skip)
            except Deadline:
                result.timeouts += 1
                continue
            finally:
                signal.setitimer(signal.ITIMER_PROF, 0)
            b = run_one(textfsm, variant, inputs, scenario, skip)
            result.checked += 1
            if a != b and args.allow_known and known_divergence(variant):
                result.known += 1
                continue
            if a != b:
                result.failures += 1
                result.report.append(f"MISMATCH {path} variant={vi} scenario={scenario}")
                for x, y in zip(a, b):
                    if x != y:
                        result.report.append(f"  ref : {repr(x)[:400]}")
                        result.report.append(f"  rust: {repr(y)[:400]}")
                        break
                if len(a) != len(b):
                    result.report.append(f"  transcript lengths differ {len(a)} {len(b)}")
    return result


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", required=True)
    ap.add_argument("--templates", required=True)
    ap.add_argument("--inputs", required=True)
    behaviour = ap.add_mutually_exclusive_group()
    behaviour.add_argument("--skip-nonparticipating", action="store_true")
    behaviour.add_argument("--keep-nonparticipating", action="store_true")
    ap.add_argument("--cross", type=int, default=3)
    ap.add_argument("--fuzz", type=int, default=2)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument(
        "--allow-known",
        action="store_true",
        help="ignore documented 2.1.1 -> development-branch fixes",
    )
    ap.add_argument(
        "--budget",
        type=float,
        default=5.0,
        help="CPU seconds allowed for the reference per combination",
    )
    ap.add_argument(
        "--jobs",
        type=int,
        default=1,
        help="worker processes (0: one per CPU); results do not depend on it",
    )
    args = ap.parse_args(argv)

    templates = sorted(glob.glob(os.path.join(args.templates, "*.textfsm")))
    if args.limit:
        templates = templates[: args.limit]
    jobs = args.jobs or os.cpu_count() or 1

    # Set up in this process first, also before starting workers: bad inputs
    # (a missing reference, an undecodable .raw file) fail here with their own
    # error instead of inside every worker.
    _setup(args)
    total = Result()
    executor = None
    if jobs > 1:
        # Not multiprocessing.Pool: it replaces a worker whose initializer fails,
        # forever, and waits forever on a worker that died. ProcessPoolExecutor
        # raises BrokenProcessPool here in both cases.
        executor = ProcessPoolExecutor(jobs, initializer=_setup, initargs=(args,))
        # Results arrive in template order, so reports read like a serial run.
        results = executor.map(check_template, templates)
    else:
        results = map(check_template, templates)
    completed = False
    try:
        for result in results:
            total.checked += result.checked
            total.failures += result.failures
            total.known += result.known
            total.timeouts += result.timeouts
            for line in result.report:
                print(line)
            if total.failures > 20:
                print("too many failures")
                return 1
        completed = True
    finally:
        if executor is not None:
            # Unless every template finished, do not wait for the ones still
            # running (one can take a minute when the reference keeps hitting
            # --budget): too many mismatches, Ctrl-C or any error lands here.
            # terminate_workers() is Python 3.14+ and must come before
            # shutdown(), which forgets the workers; older Pythons let them
            # finish.
            if not completed and hasattr(executor, "terminate_workers"):
                executor.terminate_workers()
            executor.shutdown(wait=completed, cancel_futures=True)
    print(
        f"checked {total.checked} template/scenario combinations, "
        f"{total.failures} mismatches, {total.known} known divergences, "
        f"{total.timeouts} skipped (reference over budget)",
    )
    return 1 if total.failures else 0


if __name__ == "__main__":
    sys.exit(main())
