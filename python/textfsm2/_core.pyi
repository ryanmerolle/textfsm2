"""Type stubs for the Rust extension module (src/lib.rs).

Internal API: used by textfsm2.parser, not part of textfsm's public interface.
"""

from collections.abc import Callable
from typing import Any, TypeAlias, final

__version__: str

class TemplateError(Exception):
    """Template syntax error (internal)."""

class FSMError(Exception):
    """FSM 'Error' action raised (internal)."""

# A value: (name, regex, template, options).
ValueDesc: TypeAlias = tuple[str, str, str, tuple[str, ...]]
# A rule: (match, regex, line_op, record_op, new_state, line_num).
RuleDesc: TypeAlias = tuple[str, str, str, str, str, int]
StateDesc: TypeAlias = tuple[str, tuple[RuleDesc, ...]]

@final
class Program:
    """A compiled, immutable template, shared between TextFSM instances."""

    @property
    def line_num(self) -> int:
        """Return the number of lines parsed from the template."""

    def describe(self) -> tuple[tuple[ValueDesc, ...], tuple[StateDesc, ...]]:
        """Return value and state descriptors for lazy Python materialisation."""

    def header(self) -> list[str]:
        """Return the ordered list of value names."""

    def rows_to_dicts(self, rows: list[Any]) -> list[dict[str, Any]] | None:
        """Convert parsed row lists into dicts keyed by value name, or None."""

    def values_by_attrib(self, attribute: str) -> list[str]:
        """Return the value names that carry the given builtin option."""

    def engines(self) -> list[tuple[str, str]]:
        """Return ``(pattern, engine)`` diagnostics for every compiled pattern."""

    def memory_usage(self) -> int:
        """Return heap bytes held by the compiled automata of this template."""

    def __reduce__(
        self,
    ) -> tuple[Callable[..., Program | None], tuple[Any, ...]]:
        """Pickle as ``compile_template(lines, max_name_len)``."""

    def __copy__(self) -> Program:
        """Return ``self`` (compiled programs are immutable)."""

    def __deepcopy__(self, memo: object, /) -> Program:
        """Return ``self`` (compiled programs are immutable)."""

@final
class Machine:
    """Runtime state of one TextFSM instance."""

    def __new__(cls, program: Program) -> Machine:
        """Create a new runtime state initialised for ``program``."""

    @property
    def program(self) -> Program:
        """Return the compiled ``Program`` executed by this machine."""

    @property
    def state_name(self) -> str:
        """Return the name of the current FSM state."""

    @property
    def state_index(self) -> int:
        """Return the index of the current FSM state in definition order."""

    def reset(self) -> None:
        """Reset runtime state back to ``Start`` and clear all values."""

    def run(
        self,
        text: str,
        eof: bool,
        skip_unmatched: bool,
        result: list[Any],
    ) -> bool:
        """Run ``ParseText`` in Rust, appending records to ``result``."""

    def export_values(self) -> list[tuple[Any, Any, list[Any]]]:
        """Export per-value ``(value, filldown_memory, list_items)`` tuples."""

    def import_state(
        self,
        state_index: int,
        state_name: str,
        values: list[Any],
    ) -> bool:
        """Replace runtime state from Python objects; return False if unsupported."""

    def __reduce__(self) -> tuple[Callable[..., Machine], tuple[Any, ...]]:
        """Pickle as ``_machine_from_state(lines, max_name_len, ...)``."""

    def __copy__(self) -> Machine:
        """Return a shallow copy of this machine's runtime state."""

    def __deepcopy__(self, memo: object, /) -> Machine:
        """Return a deep copy of this machine's runtime state."""

def compile_template(lines: list[str], max_name_len: int) -> Program | None:
    """Compile template lines into a cached ``Program``, or None to fall back."""

def cache_clear() -> None:
    """Drop all cached compiled templates."""

def cache_info() -> tuple[int, int, int, int]:
    """Return ``(hits, misses, maxsize, currsize)`` for the template cache."""

def set_scratch_pool(size: int) -> None:
    """Set the maximum number of pooled search caches per compiled template."""

def set_cache_size(size: int) -> None:
    """Set the maximum number of templates kept in the process-wide cache."""

def _machine_from_state(
    lines: list[str],
    max_name_len: int,
    state_index: int,
    state_name: str,
    values: list[Any],
) -> Machine:
    """Reconstruct a pickled ``Machine`` from template lines and exported state."""

def _translate(pattern: str) -> dict[str, Any] | None:
    """Translate a Python regex to Rust syntax for diagnostics, or None."""

def _rust_matches(pattern: str, chars: str) -> str:
    """Return characters of ``chars`` matched by the Rust translation of ``pattern``."""
