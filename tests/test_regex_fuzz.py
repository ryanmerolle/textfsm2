"""Fuzz the Python->Rust regex translation against CPython's `re`.

Random patterns are drawn from a grammar that leans on Python-specific syntax
(literal braces, `\\<`, `{,n}`, `[` inside classes, octal escapes, inline
flags, lookarounds, backreferences, possessive quantifiers). Each pattern is
embedded in a TextFSM template and the parse result is compared with what
`re.match` says the reference implementation would produce.
"""

import contextlib
import io
import os
import random
import re
import signal

import pytest
import textfsm2 as textfsm

ATOMS = [
    "a",
    "b",
    "ab",
    "x",
    "0",
    "9",
    " ",
    "-",
    ":",
    ".",
    r"\.",
    r"\d",
    r"\D",
    r"\w",
    r"\W",
    r"\s",
    r"\S",
    r"\b",
    r"\B",
    r"\<",
    r"\>",
    r"\-",
    r"\:",
    r"\/",
    r"\#",
    "#",
    "{",
    "}",
    "a{",
    "{a}",
    "{}",
    r"\{",
    r"\}",
    "]",
    "&",
    "~",
    '"',
    "'",
    r"\x41",
    r"\101",
    r"\0",
    r"\t",
    r"b",
    "[ab]",
    "[^ab]",
    "[a-c]",
    "[]a]",
    "[a-]",
    "[-a]",
    r"[\]]",
    "[[]",
    r"[\d.]",
    r"[\w-]",
    r"[^\s]",
    r"[\S]",
    "[&&]",
    "[~~]",
    "[--a]",
    r"[\b]",
    r"[\x41-\x43]",
    "[.]",
    "[$]",
    "[|]",
    "(?:a|b)",
    "$",
    "^",
    r"\A",
    r"\Z",
    ".",
    "\u00e9",
    "[\u00e9-\u00f6]",
    "\u0394",
    "[^\u00e9]",
    "k",
    "K",
    "s",
    "i",
]
QUANTS = [
    "",
    "",
    "",
    "*",
    "+",
    "?",
    "*?",
    "+?",
    "??",
    "{2}",
    "{1,2}",
    "{,2}",
    "{2,}",
    "{,}",
    "{1,2}?",
    "*+",
    "++",
]
TEXT_CHARS = "aabbx09 -:.{}[]#&~\"'<>/AB\tc_kKsSiI"
# Non-ASCII characters on which CPython and the Rust Unicode tables differ
# (or which exercise the lazily compiled Unicode engine).
NON_ASCII = "\u00e9\u0394\u00a0\u2003\u212a\u017f\u00b2\u0661\u0130\u0131\u0301\x1f\u00df"


def gen(rng, depth=0):
    parts = []
    for _ in range(rng.randint(1, 4)):
        r = rng.random()
        if depth < 3 and r < 0.15:
            inner = gen(rng, depth + 1)
            kind = rng.choice(
                [
                    "(",
                    "(?:",
                    "(?=",
                    "(?!",
                    "(?<=x)(",
                    "(?i:",
                    f"(?P<n{rng.randrange(1000)}>",
                ],
            )
            if kind == "(?<=x)(":
                parts.append("(?<=x)(" + inner + ")")
            else:
                parts.append(kind + inner + ")")
        elif depth < 3 and r < 0.2:
            parts.append(gen(rng, depth + 1) + "|" + gen(rng, depth + 1))
        else:
            parts.append(rng.choice(ATOMS))
        parts[-1] += rng.choice(QUANTS)
    if depth == 0 and rng.random() < 0.05:
        parts.insert(0, rng.choice(["(?i)", "(?s)", "(?a)", "(?ai)"]))
    return "".join(parts)


def gen_text(rng):
    alphabet = TEXT_CHARS + NON_ASCII if rng.random() < 0.3 else TEXT_CHARS
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 12)))


def expected_rows(pattern, lines):
    regex = re.compile(f"(?P<M>{pattern})")
    rows = []
    for line in lines:
        m = regex.match(line)
        if m:
            rows.append([m.group("M") or ""])
    return rows


def template_for(pattern):
    """The pattern is a Value: exercises captures."""
    return f"Value M ({pattern})\n\nStart\n  ^${{M}} -> Record\n"


def existence_template_for(pattern):
    """The pattern has no Value groups: only whether it matches matters."""
    return (
        "Value L (.*)\n\nStart\n  ^${{L}} -> Continue\n"
        "  ^(?:{}) -> Record\n  ^.* -> Clear\n".format(pattern.replace("$", "$$"))
    )


def expected_existence_rows(pattern, lines):
    regex = re.compile(f"(?:{pattern})")
    return [[line] for line in lines if regex.match(line)]


SEEDS = int(os.environ.get("TEXTFSM_FUZZ_SEEDS", "40"))


class _Deadline(Exception):
    pass


@contextlib.contextmanager
def deadline(seconds):
    """Interrupts catastrophic backtracking (CPython's sre checks signals).

    Some random patterns backtrack exponentially in CPython. textfsm2 hands
    exactly those patterns to CPython too, so both sides would hang alike;
    such patterns are skipped.
    """
    if not hasattr(signal, "setitimer"):
        yield
        return

    def Handler(signum, frame):
        raise _Deadline()

    old = signal.signal(signal.SIGALRM, Handler)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


@pytest.mark.filterwarnings("ignore::FutureWarning")
@pytest.mark.parametrize("seed", range(SEEDS))
def test_regex_translation_matches_cpython(seed):
    rng = random.Random(seed)
    checked = 0
    for _ in range(150):
        pattern = gen(rng)
        if pattern.startswith("(?") and pattern[2] not in ":=!<P":
            continue  # global flags cannot be wrapped in the Value group
        try:
            re.compile(f"(?P<M>{pattern})")
        except (re.error, OverflowError, RecursionError):
            continue
        lines = [gen_text(rng) for _ in range(20)]
        text = "\n".join(lines)
        try:
            fsm = textfsm.TextFSM(io.StringIO(template_for(pattern)))
        except textfsm.TextFSMTemplateError:
            continue  # e.g. a ')' at the end that TextFSM's Value check rejects
        try:
            with deadline(0.5):
                want = expected_rows(pattern, text.splitlines())
                want_existence = expected_existence_rows(pattern, text.splitlines())
        except _Deadline:
            continue
        got = fsm.ParseText(text)
        assert got == want, (
            f"pattern {pattern!r} engine={fsm._program and fsm._program.engines()!r}"
        )
        fsm = textfsm.TextFSM(io.StringIO(existence_template_for(pattern)))
        got = fsm.ParseText(text)
        assert got == want_existence, (
            f"existence: pattern {pattern!r} engine={fsm._program and fsm._program.engines()!r}"
        )
        checked += 1
    assert checked > 50
