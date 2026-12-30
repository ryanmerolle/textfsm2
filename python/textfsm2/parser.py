#!/usr/bin/env python
#
# Copyright 2010 Google Inc. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
# implied. See the License for the specific language governing
# permissions and limitations under the License.

"""Template based text parser.

This module implements a parser, intended to be used for converting
human readable text, such as command output from a router CLI, into
a list of records, containing values extracted from the input text.

A simple template language is used to describe a state machine to
parse a specific type of text input, returning a record of values
for each input entity.
"""

# Implementation note (textfsm2): this module keeps the complete public and
# private API of the reference Python implementation. Template compilation and
# the FSM itself run in the Rust extension `textfsm2._core` whenever the
# behaviour is guaranteed to be identical (builtin options, no overridden FSM
# hooks); the original Python code below remains the reference path for
# everything else (custom option classes, subclass hooks, direct calls to the
# internal methods).

import getopt
import inspect
import os as _os
import re
import string
import sys
import threading
from collections.abc import Iterable
from typing import IO, Any, cast

from textfsm2 import _core


# Tuning for the Rust core (see README): number of compiled templates kept in
# the process-wide cache, and warmed search caches kept per template.
def _ApplyEnvSettings() -> None:
    """Apply TEXTFSM_CACHE_SIZE and TEXTFSM_SCRATCH_POOL environment settings."""
    for name, setter in (
        ("TEXTFSM_CACHE_SIZE", _core.set_cache_size),
        ("TEXTFSM_SCRATCH_POOL", _core.set_scratch_pool),
    ):
        if raw := _os.environ.get(name):
            value = int(raw)
            if value < 0:
                raise ValueError(f"{name} must be non-negative, got {value}")
            setter(value)


_ApplyEnvSettings()

# Serializes lazy Python object-model materialization across concurrent readers
# without adding an unpicklable lock attribute to TextFSM instances.
# Reentrant: OnCreateOptions callbacks run under it and may read another
# (or the same) lazy FSM's attributes, which materializes again.
_MATERIALIZE_LOCK = threading.RLock()


class Error(Exception):
    """Base class for errors."""


class UsageError(Exception):
    """Error in command line execution."""


class TextFSMError(Error):
    """Error in the FSM state execution."""


class TextFSMTemplateError(Error):
    """Errors while parsing templates."""


# The below exceptions are internal state change triggers
# and not used as Errors.
class FSMAction(Exception):  # pylint: disable=g-bad-exception-name
    """Base class for actions raised with the FSM."""


class SkipRecord(FSMAction):  # pylint: disable=g-bad-exception-name
    """Indicate a record is to be skipped."""


class SkipValue(FSMAction):  # pylint: disable=g-bad-exception-name
    """Indicate a value is to be skipped."""


class TextFSMOptions:
    """Class containing all valid TextFSMValue options.

    Each nested class here represents a TextFSM option. The format
    is "option<name>".
    Each class may override any of the methods inside the OptionBase class.

    A user of this module can extend options by subclassing
    TextFSMOptionsBase, adding the new option class(es), then passing
    that new class to the TextFSM constructor with the 'option_class'
    argument.
    """

    class OptionBase:
        """Factory methods for option class.

        Attributes:
          name: The name of the option.
          value: A TextFSMValue, the parent Value.
        """

        def __init__(self, value: "TextFSMValue") -> None:
            """Initialise the option for the given TextFSMValue."""
            self.value = value

        @property
        def name(self) -> str:
            """Return the option's name."""
            return self.__class__.__name__.replace("option", "")

        def OnCreateOptions(self) -> None:
            """Called after all options have been parsed for a Value."""

        def OnClearVar(self) -> None:
            """Called when value has been cleared."""

        def OnClearAllVar(self) -> None:
            """Called when a value has clearalled."""

        def OnAssignVar(self) -> None:
            """Called when a matched value is being assigned."""

        def OnGetValue(self) -> None:
            """Called when the value name is being requested."""

        def OnSaveRecord(self) -> None:
            """Called just prior to a record being committed."""

    @classmethod
    def ValidOptions(cls) -> list[str]:
        """Returns a list of valid option names."""
        valid_options = []
        for obj_name in dir(cls):
            obj = getattr(cls, obj_name)
            if inspect.isclass(obj) and issubclass(obj, cls.OptionBase):
                valid_options.append(obj_name)
        return valid_options

    @classmethod
    def GetOption(cls, name: str) -> type["TextFSMOptions.OptionBase"]:
        """Returns the class of the requested option name."""
        return getattr(cls, name)

    class Required(OptionBase):
        """The Value must be non-empty for the row to be recorded."""

        def OnSaveRecord(self) -> None:
            """Skip the record if the value is empty."""
            if not self.value.value:
                raise SkipRecord

    class Filldown(OptionBase):
        """Value defaults to the previous line's value."""

        def OnCreateOptions(self) -> None:
            """Initialise the remembered filldown value."""
            self._myvar = None

        def OnAssignVar(self) -> None:
            """Remember the newly assigned value for subsequent records."""
            self._myvar = self.value.value

        def OnClearVar(self) -> None:
            """Restore the remembered value when clearing the record."""
            self.value.value = self._myvar

        def OnClearAllVar(self) -> None:
            """Clear the remembered filldown value."""
            self._myvar = None

    class Fillup(OptionBase):
        """Like Filldown, but upwards until it finds a non-empty entry."""

        def OnAssignVar(self) -> None:
            """Back-fill earlier records whose column is still empty."""
            # If value is set, copy up the results table, until we
            # see a set item.
            if self.value.value:
                # Get index of relevant result column.
                value_idx = self.value.fsm.values.index(self.value)  # ty: ignore[missing-union-attribute]
                # Go up the list from the end until we see a filled value.
                # pylint: disable=protected-access
                for result in reversed(self.value.fsm._result):  # ty: ignore[missing-union-attribute]
                    if result[value_idx]:
                        # Stop when a record has this column already.
                        break
                    # Otherwise set the column value.
                    result[value_idx] = self.value.value

    class Key(OptionBase):
        """Value constitutes part of the Key of the record."""

    class List(OptionBase):
        # pylint: disable=g-space-before-docstring-summary
        r"""Value takes the form of a list.

        If the value regex contains nested match groups in the form (?P<name>regex),
        instead of adding a string to the list, we add a dictionary of the groups.

        Eg.
        Value List ((?P<name>\w+)\s+(?P<age>\d+)) would create results like:
            [{'name': 'Bob', 'age': 32}]

        Do not give nested groups the same name as other values in the template.
        """

        def OnCreateOptions(self) -> None:
            """Initialise the accumulated list."""
            self.OnClearAllVar()

        def OnAssignVar(self) -> None:
            """Append the matched string (or nested group dict) to the list."""
            # Nested matches will have more than one match group
            if self.value.compiled_regex.groups > 1:
                match = self.value.compiled_regex.match(self.value.value)
            else:
                match = None
            # If the List-value regex has match-groups defined, add the resulting
            # dict to the list. Otherwise, add the string that was matched
            if match and match.groupdict():
                self._value.append(match.groupdict())
            else:
                self._value.append(self.value.value)

        def OnClearVar(self) -> None:
            """Reset the accumulated list unless Filldown is also set."""
            if "Filldown" not in self.value.OptionNames():
                self._value = []

        def OnClearAllVar(self) -> None:
            """Clear the accumulated list."""
            self._value = []

        def OnSaveRecord(self) -> None:
            """Copy the accumulated list into the value before saving."""
            self.value.value = list(self._value)


class TextFSMValue:
    """A TextFSM value.

    A value has syntax like:

    'Value Filldown,Required helloworld (.*)'

    Where 'Value' is a keyword.
    'Filldown' and 'Required' are options.
    'helloworld' is the value name.
    '(.*) is the regular expression to match in the input data.

    Attributes:
      compiled_regex: (regexp), Compiled regex for nested matching of List values.
      max_name_len: (int), maximum character length os a variable name.
      name: (str), Name of the value.
      options: (list), A list of current Value Options.
      regex: (str), Regex which the value is matched on.
      template: (str), regexp with named groups added.
      fsm: A TextFSMBase(), the containing FSM.
      value: (str), the current value.
    """

    # The class which contains valid options.

    def __init__(
        self,
        fsm: "TextFSM | None" = None,
        max_name_len: int = 48,
        options_class: type[TextFSMOptions] | None = None,
    ) -> None:
        """Initialise a new TextFSMValue."""
        self.max_name_len = max_name_len
        # Always set once the declaration is parsed.
        self.name: str = None  # ty: ignore[invalid-assignment]
        self.options: list[TextFSMOptions.OptionBase] = []
        self.regex: str | None = None
        self.value: Any = None
        self.fsm = fsm
        self._options_cls = options_class

    def AssignVar(self, value: Any) -> None:
        """Assign a value to this Value."""
        self.value = value
        # Call OnAssignVar on options.
        _ = [option.OnAssignVar() for option in self.options]

    def ClearVar(self) -> None:
        """Clear this Value."""
        self.value = None
        # Call OnClearVar on options.
        _ = [option.OnClearVar() for option in self.options]

    def ClearAllVar(self) -> None:
        """Clear this Value."""
        self.value = None
        # Call OnClearAllVar on options.
        _ = [option.OnClearAllVar() for option in self.options]

    def Header(self) -> str:
        """Fetch the header name of this Value."""
        # Call OnGetValue on options.
        _ = [option.OnGetValue() for option in self.options]
        return self.name

    def OptionNames(self) -> list[str]:
        """Returns a list of option names for this Value."""
        return [option.name for option in self.options]

    def Parse(self, value: str) -> None:
        """Parse a 'Value' declaration.

        Args:
          value: String line from a template file, must begin with 'Value '.

        Raises:
          TextFSMTemplateError: Value declaration contains an error.
        """

        value_line = value.split(" ")
        if len(value_line) < 3:
            raise TextFSMTemplateError("Expect at least 3 tokens on line.")

        if not value_line[2].startswith("("):
            # Options are present
            options = value_line[1]
            for option in options.split(","):
                self._AddOption(option)
            # Call option OnCreateOptions callbacks
            _ = [option.OnCreateOptions() for option in self.options]

            self.name = value_line[2]
            self.regex = " ".join(value_line[3:])
        else:
            # There were no valid options, so there are no options.
            # Treat this argument as the name.
            self.name = value_line[1]
            self.regex = " ".join(value_line[2:])

        if len(self.name) > self.max_name_len or "\\" in self.name:
            raise TextFSMTemplateError(
                f"Invalid Value name '{self.name}' or name too long.",
            )

        # google/textfsm#154: an odd number of backslashes before the final ')'
        # means it is escaped; an even number (e.g. `(boo\\)`) is allowed.
        backslashes = len(self.regex[:-1]) - len(self.regex[:-1].rstrip("\\"))
        if not self.regex or self.regex[0] != "(" or self.regex[-1] != ")" or backslashes % 2:
            raise TextFSMTemplateError(
                f"Value '{self.regex}' must be contained within a '()' pair.",
            )
        try:
            compiled_regex = re.compile(self.regex)
        except re.error as exc:
            raise TextFSMTemplateError(str(exc)) from exc

        self.template = f"(?P<{self.name}>{self.regex[1:]}"

        # Compile and store the regex object only on List-type values for use in
        # nested matching
        if any(isinstance(x, TextFSMOptions.List) for x in self.options):
            self.compiled_regex = compiled_regex

    @classmethod
    def _FromParts(
        cls,
        fsm: "TextFSM",
        max_name_len: int,
        options_class: type[TextFSMOptions],
        name: str,
        regex: str,
        template: str,
        option_names: Iterable[str],
    ) -> "TextFSMValue":
        """Builds a Value that the Rust core has already parsed and validated."""
        value = cls(fsm=fsm, max_name_len=max_name_len, options_class=options_class)
        for option_name in option_names:
            value.options.append(options_class.GetOption(option_name)(value))
        _ = [option.OnCreateOptions() for option in value.options]
        value.name = name
        value.regex = regex
        value.template = template
        if any(isinstance(x, TextFSMOptions.List) for x in value.options):
            value.compiled_regex = re.compile(regex)
        return value

    def _AddOption(self, name: str) -> None:
        """Add an option to this Value.

        Args:
          name: (str), the name of the Option to add.

        Raises:
          TextFSMTemplateError: If option is already present or
            the option does not exist.
        """

        # Check for duplicate option declaration
        if name in [option.name for option in self.options]:
            raise TextFSMTemplateError(f'Duplicate option "{name}"')

        # Create the option object
        try:
            option = self._options_cls.GetOption(name)(self)  # ty: ignore[missing-union-attribute]
        except AttributeError as exc:
            raise TextFSMTemplateError(f'Unknown option "{name}"') from exc

        self.options.append(option)

    def OnSaveRecord(self) -> None:
        """Called just prior to a record being committed."""
        _ = [option.OnSaveRecord() for option in self.options]

    def __str__(self) -> str:
        """Prints out the FSM Value, mimic the input file."""

        if self.options:
            return f"Value {','.join(self.OptionNames())} {self.name} {self.regex}"
        return f"Value {self.name} {self.regex}"


class CopyableRegexObject:
    """Like a re.RegexObject, but can be copied."""

    def __init__(self, pattern: str) -> None:
        """Compile and store the regular expression pattern."""
        self.pattern = pattern
        self.regex = re.compile(pattern)

    @classmethod
    def _Lazy(cls, pattern: str) -> "CopyableRegexObject":
        """Returns an object whose regex is compiled on first use.

        Used for rules compiled by the Rust core, which never needs the Python
        regex object; it is only built if user code asks for it.
        """
        obj = cls.__new__(cls)
        obj.pattern = pattern
        return obj

    def __getattr__(self, name: str) -> Any:
        """Compile and cache ``regex`` on first access for lazy instances."""
        if name == "regex" and "pattern" in self.__dict__:
            self.regex = re.compile(self.__dict__["pattern"])
            return self.regex
        raise AttributeError(
            f"'{type(self).__name__}' object has no attribute '{name}'",
        )

    def match(self, *args: Any, **kwargs: Any) -> re.Match[str] | None:  # pylint: disable=invalid-name
        """Delegate ``match`` to the underlying compiled regex."""
        return self.regex.match(*args, **kwargs)

    def sub(self, *args: Any, **kwargs: Any) -> str:  # pylint: disable=invalid-name
        """Delegate ``sub`` to the underlying compiled regex."""
        return self.regex.sub(*args, **kwargs)

    def __copy__(self) -> "CopyableRegexObject":
        """Return a shallow copy compiled from the same pattern."""
        return CopyableRegexObject(self.pattern)

    def __deepcopy__(self, unused_memo: object) -> "CopyableRegexObject":
        """Return a deep copy compiled from the same pattern."""
        return self.__copy__()


class TextFSMRule:
    """A rule in each FSM state.

    A value has syntax like:

        ^<regexp> -> Next.Record State2

    Where '<regexp>' is a regular expression.
    'Next' is a Line operator.
    'Record' is a Record operator.
    'State2' is the next State.

    Attributes:
      match: Regex to match this rule.
      regex: match after template substitution.
      line_op: Operator on input line on match.
      record_op: Operator on output record on match.
      new_state: Label to jump to on action
      regex_obj: Compiled regex for which the rule matches.
      line_num: Integer row number of Value.
    """

    # Implicit default is '(regexp) -> Next.NoRecord'
    MATCH_ACTION = re.compile(r"(?P<match>.*)(\s->(?P<action>.*))")

    # The structure to the right of the '->'.
    LINE_OP = ("Continue", "Next", "Error")
    RECORD_OP = ("Clear", "Clearall", "Record", "NoRecord")

    # Line operators.
    LINE_OP_RE = "(?P<ln_op>%s)" % "|".join(LINE_OP)
    # Record operators.
    RECORD_OP_RE = "(?P<rec_op>%s)" % "|".join(RECORD_OP)
    # Line operator with optional record operator.
    OPERATOR_RE = r"(%s(\.%s)?)" % (LINE_OP_RE, RECORD_OP_RE)
    # New State or 'Error' string.
    NEWSTATE_RE = r"(?P<new_state>\w+|\".*\")"

    # Compound operator (line and record) with optional new state.
    ACTION_RE = re.compile(r"\s+%s(\s+%s)?$" % (OPERATOR_RE, NEWSTATE_RE))
    # Record operator with optional new state.
    ACTION2_RE = re.compile(r"\s+%s(\s+%s)?$" % (RECORD_OP_RE, NEWSTATE_RE))
    # Default operators with optional new state.
    ACTION3_RE = re.compile(r"(\s+%s)?$" % (NEWSTATE_RE))

    def __init__(
        self, line: str, line_num: int = -1, var_map: dict[str, str] | None = None
    ) -> None:
        """Initialise a new rule object.

        Args:
          line: (str), a template rule line to parse.
          line_num: (int), Optional line reference included in error reporting.
          var_map: Map for template (${var}) substitutions.

        Raises:
          TextFSMTemplateError: If 'line' is not a valid format for a Value entry.
        """
        self.match = ""
        self.regex = ""
        self.regex_obj = None
        self.line_op = ""  # Equivalent to 'Next'.
        self.record_op = ""  # Equivalent to 'NoRecord'.
        self.new_state = ""  # Equivalent to current state.
        self.line_num = line_num

        line = line.strip()
        if not line:
            raise TextFSMTemplateError(
                f"Null data in FSMRule. Line: {self.line_num}",
            )

        # Is there '->' action present.
        match_action = self.MATCH_ACTION.match(line)
        self.match = match_action.group("match") if match_action else line

        # Replace ${varname} entries.
        self.regex = self.match
        if var_map:
            try:
                self.regex = string.Template(self.match).substitute(var_map)
            except (ValueError, KeyError) as exc:
                raise TextFSMTemplateError(
                    f"Duplicate or invalid variable substitution: '{self.match}'. "
                    f"Line: {self.line_num}.",
                ) from exc

        try:
            # Work around a regression in Python 2.6 that makes RE Objects uncopyable.
            self.regex_obj = CopyableRegexObject(self.regex)
        except re.error as exc:
            raise TextFSMTemplateError(
                f"Invalid regular expression: '{self.regex}'. Line: {self.line_num}.",
            ) from exc

        # No '->' present, so done.
        if not match_action:
            return

        self._ParseAction(line, match_action.group("action"))

    def _ParseAction(self, line: str, action: str) -> None:
        """Parse and validate the '->' action clause of a rule."""
        # Attempt to match line.record, record-only, or implicit-default action.
        action_re = (
            self.ACTION_RE.match(action)
            or self.ACTION2_RE.match(action)
            or self.ACTION3_RE.match(action)
        )
        if not action_re:
            raise TextFSMTemplateError(
                f"Badly formatted rule '{line}'. Line: {self.line_num}.",
            )

        groups = action_re.groupdict()
        # We have a Line operator.
        if groups.get("ln_op"):
            self.line_op = groups["ln_op"]

        # We have a record operator.
        if groups.get("rec_op"):
            self.record_op = groups["rec_op"]

        # A new state was specified.
        if groups.get("new_state"):
            self.new_state = groups["new_state"]

        # Only 'Next' (or implicit 'Next') line operator can have a new_state.
        # But we allow error to have one as a warning message so we are left
        # checking that Continue does not.
        if self.line_op == "Continue" and self.new_state:
            raise TextFSMTemplateError(
                f"Action '{self.line_op}' with new state {self.new_state} "
                f"specified. Line: {self.line_num}.",
            )

        # Check that an error message is present only with the 'Error' operator.
        if self.line_op != "Error" and self.new_state and not re.match(r"\w+", self.new_state):
            raise TextFSMTemplateError(
                f"Alphanumeric characters only in state names. Line: {self.line_num}.",
            )

    @classmethod
    def _FromParts(
        cls,
        match: str,
        regex: str,
        line_op: str,
        record_op: str,
        new_state: str,
        line_num: int,
    ) -> "TextFSMRule":
        """Builds a Rule that the Rust core has already parsed and validated."""
        rule = cls.__new__(cls)
        rule.match = match
        rule.regex = regex
        rule.regex_obj = CopyableRegexObject._Lazy(regex)
        rule.line_op = line_op
        rule.record_op = record_op
        rule.new_state = new_state
        rule.line_num = line_num
        return rule

    def __str__(self) -> str:
        """Prints out the FSM Rule, mimic the input file."""

        operation = "." if self.line_op and self.record_op else ""

        operation = f"{self.line_op}{operation}{self.record_op}"

        new_state = f" {self.new_state}" if operation and self.new_state else self.new_state

        # Print with implicit defaults.
        if not (operation or new_state):
            return f"  {self.match}"

        # Non defaults.
        return f"  {self.match} -> {operation}{new_state}"


class TextFSM:
    """Parses template and creates Finite State Machine (FSM).

    Attributes:
      states: (str), Dictionary of FSMState objects.
      values: (str), List of FSMVariables.
      value_map: (map), For substituting values for names in the expressions.
      header: Ordered list of values.
      state_list: Ordered list of valid states.
    """

    # Variable and State name length.
    MAX_NAME_LEN = 48
    comment_regex = re.compile(r"^\s*#")
    state_name_re = re.compile(r"^(\w+)$")
    _DEFAULT_OPTIONS = TextFSMOptions

    # When a rule matches through an alternation branch that does not contain a
    # Value's named group, TextFSM 2.1.2 (google/textfsm#151) leaves the Value
    # unchanged; TextFSM 2.1.1 assigned None to it, and ntc-templates'
    # reference data still expects that. True (the default) follows 2.1.2; set
    # this to False, on the class, a subclass or an instance, or set the
    # environment variable TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=0, to get
    # 2.1.1's results. Unset or empty means the default.
    SKIP_NONPARTICIPATING_GROUPS = _os.environ.get(
        "TEXTFSM_SKIP_NONPARTICIPATING_GROUPS",
        "",
    ).lower() not in ("0", "false", "no", "off")

    # Attributes built on first access when the template was compiled natively.
    _LAZY_ATTRS = frozenset(
        ("states", "state_list", "values", "value_map", "_cur_state"),
    )
    # Class-level defaults, so instances created without __init__ (e.g.
    # unpickled from upstream textfsm) use the Python implementation.
    _program: _core.Program | None = None
    _machine: _core.Machine | None = None
    _lazy: _core.Program | None = None

    def __init__(
        self, template: IO[Any], options_class: type[TextFSMOptions] = _DEFAULT_OPTIONS
    ) -> None:
        """Initialises and also parses the template file."""

        self._options_cls = options_class
        # Native (Rust) program and runtime; None when using the Python engine.
        self._program = None
        self._machine = None
        # The program whose Python object model has not been built yet.
        self._lazy = None
        # Track where we are for error reporting.
        self._line_num = 0
        # Name of the current state.
        self._cur_state_name = None

        # Read and parse FSM definition.
        # Restore the file pointer once done.
        try:
            source = template
            program = None
            if (
                template
                and _CanParse(type(self))
                and options_class is TextFSMOptions
                and isinstance(self.MAX_NAME_LEN, int)
                and self.MAX_NAME_LEN >= 0
            ):
                lines = list(template)
                source = iter(lines)
                if all(type(line) is str for line in lines):
                    try:
                        program = _core.compile_template(lines, self.MAX_NAME_LEN)
                    except _core.TemplateError as exc:
                        raise TextFSMTemplateError(str(exc)) from None

            if program is None:
                self.states = {}
                # Track order of state definitions.
                self.state_list = []
                self.values = []
                self.value_map = {}
                # Run FSM in this state
                self._cur_state = None
                self._Parse(source)
            else:
                self._program = program
                self._lazy = program
                self._machine = _core.Machine(program)
                self._line_num = program.line_num
        finally:
            template.seek(0)

        # Initialise starting data.
        self.Reset()

    def __getattr__(self, name: str) -> Any:
        """Materialise lazy Python state on first access to internal FSM attributes."""
        # Only called for attributes missing from the instance: builds the Python
        # object model (values, states, ...) of a natively compiled template the
        # first time any part of it is requested.
        if name in TextFSM._LAZY_ATTRS:
            d = self.__dict__
            if d.get("_lazy") is not None:
                self._Materialize()
            if name in d:
                return d[name]
        raise AttributeError(
            f"'{type(self).__name__}' object has no attribute '{name}'",
        )

    def _NativeLazy(self) -> bool:
        """True while the Rust runtime is the sole owner of the FSM state."""
        if self._lazy is None:
            return False
        d = self.__dict__
        return "values" not in d and "states" not in d and "_cur_state" not in d

    def _Materialize(self) -> None:
        """Builds the Python object model from the compiled program."""
        with _MATERIALIZE_LOCK:
            program = self._lazy
            m = self._machine
            if program is None or m is None:
                return
            values_desc, states_desc = program.describe()
            values = [
                TextFSMValue._FromParts(
                    self,
                    self.MAX_NAME_LEN,
                    self._options_cls,
                    *desc,
                )
                for desc in values_desc
            ]
            states = {}
            state_list = []
            state_lists = []
            for name, rules in states_desc:
                rule_list = [TextFSMRule._FromParts(*rule) for rule in rules]
                states[name] = rule_list
                state_list.append(name)
                state_lists.append(rule_list)

            # Positions of the option objects that carry runtime state.
            slots = []
            for value in values:
                filldown = listopt = None
                for i, option in enumerate(value.options):
                    if type(option) is TextFSMOptions.Filldown:
                        filldown = i
                    elif type(option) is TextFSMOptions.List:
                        listopt = i
                slots.append((filldown, listopt))

            values_snap = tuple(
                (v, v.name, v.regex, tuple(v.options), getattr(v, "compiled_regex", None))
                for v in values
            )
            rules_snap = tuple(
                (
                    n,
                    l,
                    tuple(
                        (
                            r,
                            r.regex,
                            r.regex_obj,
                            r.line_op,
                            r.record_op,
                            r.new_state,
                            r.line_num,
                        )
                        for r in l
                    ),
                )
                for n, l in zip(state_list, state_lists)
            )
            if self._lazy is None:
                # A callback above materialized this FSM re-entrantly; keep
                # that model rather than replacing it with a second one.
                return
            self._native = (
                values,
                values_snap,
                states,
                rules_snap,
                state_lists,
                slots,
            )
            _ExportMachineState(m, values, slots)
            d = self.__dict__
            d.setdefault("values", values)
            d.setdefault("value_map", {v.name: v.template for v in values})
            d.setdefault("states", states)
            d.setdefault("state_list", state_list)
            d.setdefault("_cur_state", state_lists[m.state_index])
            # Clear _lazy only after _native and every lazy attribute are in
            # __dict__, so concurrent readers never observe partial state.
            self._lazy = None

    def _NativeStateIndex(self) -> int | None:
        """Index of _cur_state if the object model still matches the program."""
        values, values_snap, states, rules_snap, state_lists, _ = self._native
        d = self.__dict__
        if d.get("values") is not values or d.get("states") is not states:
            return None
        if len(values) != len(values_snap) or len(states) != len(rules_snap):
            return None
        if not _ValuesMatchSnapshot(values, values_snap):
            return None
        if not _StatesMatchSnapshot(states, rules_snap):
            return None
        cur = d.get("_cur_state")
        return next((i for i, rule_list in enumerate(state_lists) if rule_list is cur), None)

    def _NativeParseMaterialized(
        self,
        m: _core.Machine,
        text: str,
        eof: bool,
        skip: bool,
        result: list[list[Any]],
    ) -> bool:
        """Run ParseText natively when the Python object model has been materialised."""
        if self._lazy is not None:
            # Some lazy attribute was assigned directly: build the rest.
            self._Materialize()
        index = self._NativeStateIndex()
        if index is None or type(self._cur_state_name) is not str:
            return False
        values = self.values
        slots = self._native[5]
        state = _CollectMachineState(values, slots)
        if state is None or not m.import_state(index, self._cur_state_name, state):
            return False
        try:
            return m.run(text, eof, skip, result)
        except _core.FSMError as exc:
            raise TextFSMError(str(exc)) from None
        finally:
            _ExportMachineState(m, values, slots)
            self._cur_state = self._native[4][m.state_index]
            self._cur_state_name = m.state_name

    def _NativeParseText(self, text: str | None, eof: bool) -> bool:
        """Runs ParseText in the Rust core; False if it cannot be used."""
        m = self._machine
        if m is None or not _CanRun(self):
            return False
        if text:
            if type(text) is not str:
                return False
        else:
            text = ""
        result = self._result
        if type(result) is not list:
            return False
        skip = bool(self.SKIP_NONPARTICIPATING_GROUPS)

        if self._NativeLazy():
            try:
                return m.run(text, eof, skip, result)
            except _core.FSMError as exc:
                raise TextFSMError(str(exc)) from None
            finally:
                self._cur_state_name = m.state_name

        return self._NativeParseMaterialized(m, text, eof, skip, result)

    def __str__(self) -> str:
        """Returns the FSM template, mimicing the input file."""

        result = "\n".join(str(value) for value in self.values) + "\n"

        for state in self.state_list:
            result += f"\n{state}\n"
            if state_rules := "\n".join(str(rule) for rule in self.states[state]):
                result += f"{state_rules}\n"

        return result

    def Reset(self) -> None:
        """Preserves FSM but resets starting state and current record."""

        if self._machine is not None and self._NativeLazy() and _CanRun(self):
            self._machine.reset()
            self._cur_state_name = "Start"
            self._result = []
            return

        # Current state is Start state.
        self._cur_state = self.states["Start"]
        self._cur_state_name = "Start"

        # Clear table of results and current record.
        self._result = []
        self._ClearAllRecord()

    @property
    def header(self) -> list[str]:
        """Returns header."""
        return self._GetHeader()

    def _GetHeader(self) -> list[str]:
        """Returns header."""
        if self._program is not None and self._NativeLazy():
            return self._program.header()
        header = []
        for value in self.values:
            try:
                header.append(value.Header())
            except SkipValue:
                continue
        return header

    def _GetValue(self, name: str) -> TextFSMValue | None:
        """Returns the TextFSMValue object natching the requested name."""
        return next((value for value in self.values if value.name == name), None)

    def _AppendRecord(self) -> None:
        """Adds current record to result if well formed."""

        # If no Values then don't output.
        if not self.values:
            return

        cur_record = []
        for value in self.values:
            try:
                value.OnSaveRecord()
            except SkipRecord:
                self._ClearRecord()
                return
            except SkipValue:
                continue

            # Build current record into a list.
            cur_record.append(value.value)

        # If no Values in template or whole record is empty then don't output.
        if len(cur_record) == (cur_record.count(None) + cur_record.count([])):
            return

        # Replace any 'None' entries with null string ''.
        while None in cur_record:
            cur_record[cur_record.index(None)] = ""

        self._result.append(cur_record)
        self._ClearRecord()

    def _Parse(self, template: Iterable[str] | None) -> None:
        """Parses template file for FSM structure.

        Args:
          template: Valid template file.

        Raises:
          TextFSMTemplateError: If template file syntax is invalid.
        """

        if not template:
            raise TextFSMTemplateError("Null template.")

        # Parse header with Variables.
        self._ParseFSMVariables(template)

        # Parse States.
        while self._ParseFSMState(template):
            pass

        # Validate destination states.
        self._ValidateFSM()

    def _ParseValueLine(self, line: str) -> None:
        """Parse, validate, and register a single 'Value ' declaration line."""
        try:
            value = TextFSMValue(
                fsm=self,
                max_name_len=self.MAX_NAME_LEN,
                options_class=self._options_cls,
            )
            value.Parse(line)
        except TextFSMTemplateError as exc:
            raise TextFSMTemplateError(
                f"{exc} Line {self._line_num}.",
            ) from exc

        if value.name in self.header:
            raise TextFSMTemplateError(
                f"Duplicate declarations for Value '{value.name}'. Line: {self._line_num}.",
            )

        try:
            self._ValidateOptions(value)
        except TextFSMTemplateError as exc:
            raise TextFSMTemplateError(
                f"{exc} Line {self._line_num}.",
            ) from exc

        self.values.append(value)
        self.value_map[value.name] = value.template

    def _ParseFSMVariables(self, template: Iterable[str]) -> None:
        """Extracts Variables from start of template file.

        Values are expected as a contiguous block at the head of the file.
        These will be line separated from the State definitions that follow.

        Args:
          template: Valid template file, with Value definitions at the top.

        Raises:
          TextFSMTemplateError: If syntax or semantic errors are found.
        """

        self.values = []

        for line in template:
            self._line_num += 1
            line = line.rstrip()

            # Blank line signifies end of Value definitions.
            if not line:
                return
            if not isinstance(line, str):
                line = line.decode("utf-8")
            # Skip commented lines.
            if self.comment_regex.match(line):
                continue

            if line.startswith("Value "):
                self._ParseValueLine(line)
            # The line has text but without the 'Value ' prefix.
            elif not self.values:
                raise TextFSMTemplateError("No Value definitions found.")
            else:
                raise TextFSMTemplateError(
                    f"Expected blank line after last Value entry. Line: {self._line_num}.",
                )

    def _ValidateOptions(self, value: TextFSMValue) -> None:
        """Checks that combination of Options is valid."""
        # Always passes in base class.

    def _ParseStateHeader(self, template: Iterable[str]) -> str:
        """Read and register the next state name from ``template``."""
        for line in template:
            self._line_num += 1
            line = line.rstrip()
            if not isinstance(line, str):
                line = line.decode("utf-8")
            # First line is state definition
            if not line or self.comment_regex.match(line):
                continue
            # Ensure statename has valid syntax and is not a reserved word.
            if (
                not self.state_name_re.match(line)
                or len(line) > self.MAX_NAME_LEN
                or line in TextFSMRule.LINE_OP
                or line in TextFSMRule.RECORD_OP
            ):
                raise TextFSMTemplateError(
                    f"Invalid state name: '{line}'. Line: {self._line_num}",
                )

            if line in self.states:
                raise TextFSMTemplateError(
                    f"Duplicate state name: '{line}'. Line: {self._line_num}",
                )
            self.states[line] = []
            self.state_list.append(line)
            return line
        return ""

    def _ParseStateRules(self, template: Iterable[str], state_name: str) -> None:
        """Read and append all rules belonging to ``state_name``."""
        for line in template:
            self._line_num += 1
            line = line.rstrip()

            # Finish rules processing on blank line.
            if not line:
                break
            if not isinstance(line, str):
                line = line.decode("utf-8")
            if self.comment_regex.match(line):
                continue

            # A rule within a state, starts with 1 or 2 spaces, or a tab.
            if not line.startswith((" ^", "  ^", "\t^")):
                raise TextFSMTemplateError(
                    f"Missing white space or carat ('^') before rule. Line: {self._line_num}",
                )

            self.states[state_name].append(
                TextFSMRule(line, self._line_num, self.value_map),
            )

    def _ParseFSMState(self, template: Iterable[str] | None) -> str | None:
        """Extracts State and associated Rules from body of template file.

        After the Value definitions the remainder of the template is
        state definitions. The routine is expected to be called iteratively
        until no more states remain - indicated by returning None.

        The routine checks that the state names are a well formed string, do
        not clash with reserved names and are unique.

        Args:
          template: Valid template file after Value definitions have already been
            read.

        Returns:
          Name of the state parsed from file. None otherwise.

        Raises:
          TextFSMTemplateError: If any state definitions are invalid.
        """

        if not template:
            return None

        # Strip off extra white space lines (including comments).
        state_name = self._ParseStateHeader(template)

        # Parse each rule in the state.
        self._ParseStateRules(template, state_name)

        return state_name

    def _ValidateStateRules(self, state: str) -> None:
        """Verify that every jump destination in ``state`` exists."""
        for rule in self.states[state]:
            if rule.line_op == "Error":
                continue
            if not rule.new_state or rule.new_state in ("End", "EOF"):
                continue
            if rule.new_state not in self.states:
                raise TextFSMTemplateError(
                    f"State '{rule.new_state}' not found, referenced in state '{state}'",
                )

    def _ValidateFSM(self) -> bool:
        """Checks state names and destinations for validity.

        Each destination state must exist, be a valid name and
        not be a reserved name.
        There must be a 'Start' state and if 'EOF' or 'End' states are specified,
        they must be empty.

        Returns:
          True if FSM is valid.

        Raises:
          TextFSMTemplateError: If any state definitions are invalid.
        """

        # Must have 'Start' state.
        if "Start" not in self.states:
            raise TextFSMTemplateError("Missing state 'Start'.")

        # 'End/EOF' state (if specified) must be empty.
        if self.states.get("End"):
            raise TextFSMTemplateError("Non-Empty 'End' state.")

        if self.states.get("EOF"):
            raise TextFSMTemplateError("Non-Empty 'EOF' state.")

        # Remove 'End' state.
        if "End" in self.states:
            del self.states["End"]
            self.state_list.remove("End")

        # Ensure jump states are all valid.
        for state in self.states:
            self._ValidateStateRules(state)

        return True

    def ParseText(self, text: str | None, eof: bool = True) -> list[list[Any]]:
        """Passes CLI output through FSM and returns list of tuples.

        First tuple is the header, every subsequent tuple is a row.

        Args:
          text: (str), Text to parse with embedded newlines.
          eof: (boolean), Set to False if we are parsing only part of the file.
            Suppresses triggering EOF state.

        Raises:
          TextFSMError: An error occurred within the FSM.

        Returns:
          List of Lists.
        """

        if self._NativeParseText(text, eof):
            return self._result

        lines = text.splitlines() if text else []

        for line in lines:
            self._CheckLine(line)
            if self._cur_state_name in ("End", "EOF"):
                break

        if self._cur_state_name != "End" and "EOF" not in self.states and eof:
            # Implicit EOF performs Next.Record operation.
            # Suppressed if Null EOF state is instantiated.
            self._AppendRecord()

        return self._result

    def ParseTextToDicts(self, text: str | None, eof: bool = True) -> list[dict[str, Any]]:
        """Calls ParseText and turns the result into list of dicts.

        List items are dicts of rows, dict key is column header and value is column
        value.

        Args:
          text: (str), Text to parse with embedded newlines.
          eof: (boolean), Set to False if we are parsing only part of the file.
            Suppresses triggering EOF state.

        Raises:
          TextFSMError: An error occurred within the FSM.

        Returns:
          List of dicts.
        """

        result_lists = self.ParseText(text, eof)

        if (
            self._program is not None
            and self._NativeLazy()
            and _CanFastHeader(self)
            and type(result_lists) is list
        ):
            dicts = self._program.rows_to_dicts(result_lists)
            if dicts is not None:
                return dicts

        if self._NativeLazy() and _CanFastHeader(self):
            # The header cannot change between rows; compute it once.
            header = self.header
            return [dict(zip(header, row)) for row in result_lists]

        return [dict(zip(self.header, row)) for row in result_lists]

    def _AssignMatchedVars(self, matched: re.Match[str]) -> None:
        """Assign all participating named groups from a rule match."""
        for name, text in matched.groupdict().items():
            if text is None and self.SKIP_NONPARTICIPATING_GROUPS:
                continue  # Group not part of the matched branch.
            self._AssignVar(matched, name)

    def _CheckLine(self, line: str) -> None:
        """Passes the line through each rule until a match is made.

        Args:
          line: A string, the current input line.
        """
        for rule in self._cur_state:  # ty: ignore[not-iterable]
            if not (matched := self._CheckRule(rule, line)):
                continue
            self._AssignMatchedVars(matched)

            if self._Operations(rule, line):
                # Not a Continue so check for state transition.
                if rule.new_state:
                    if rule.new_state not in ("End", "EOF"):
                        self._cur_state = self.states[rule.new_state]
                    self._cur_state_name = rule.new_state
                break

    def _CheckRule(self, rule: TextFSMRule, line: str) -> re.Match[str] | None:
        """Check a line against the given rule.

        This is a separate method so that it can be overridden by
        a debugging tool.

        Args:
          rule: A TextFSMRule(), the rule to check.
          line: A str, the line to check.

        Returns:
          A regex match object.
        """
        return rule.regex_obj.match(line)  # ty: ignore[missing-union-attribute]

    def _AssignVar(self, matched: re.Match[str], value: str) -> None:
        """Assigns variable into current record from a matched rule.

        If a record entry is a list then append, otherwise values are replaced.

        Groups that did not participate in the match leave the value unchanged.

        Args:
          matched: (regexp.match) Named group for each matched value.
          value: (str) The matched value.
        """
        self._value = self._GetValue(value)
        if self._value is not None:
            self._value.AssignVar(matched.group(value))

    def _Operations(self, rule: TextFSMRule, line: str) -> bool:
        """Operators on the data record.

        Operators come in two parts and are a '.' separated pair:

          Operators that effect the input line or the current state (line_op).
            'Next'      Get next input line and restart parsing (default).
            'Continue'  Keep current input line and continue resume parsing.
            'Error'     Unrecoverable input discard result and raise Error.

          Operators that affect the record being built for output (record_op).
            'NoRecord'  Does nothing (default)
            'Record'    Adds the current record to the result.
            'Clear'     Clears non-Filldown data from the record.
            'Clearall'  Clears all data from the record.

        Args:
          rule: FSMRule object.
          line: A string, the current input line.

        Returns:
          True if state machine should restart state with new line.

        Raises:
          TextFSMError: If Error state is encountered.
        """
        # First process the Record operators.
        if rule.record_op == "Record":
            self._AppendRecord()

        elif rule.record_op == "Clear":
            # Clear record.
            self._ClearRecord()

        elif rule.record_op == "Clearall":
            # Clear all record entries.
            self._ClearAllRecord()

        # Lastly process line operators.
        if rule.line_op == "Error":
            if rule.new_state:
                raise TextFSMError(
                    f"Error: {rule.new_state}. Rule Line: {rule.line_num}. Input Line: {line}.",
                )

            raise TextFSMError(
                f"State Error raised. Rule Line: {rule.line_num}. Input Line: {line}",
            )

        # Continue: carry on with the current line, without returning to the
        # start of the state. Otherwise back to the start of the current state
        # with a new line.
        return rule.line_op != "Continue"

    def _ClearRecord(self) -> None:
        """Remove non 'Filldown' record entries."""
        _ = [value.ClearVar() for value in self.values]

    def _ClearAllRecord(self) -> None:
        """Remove all record entries."""
        _ = [value.ClearAllVar() for value in self.values]

    def GetValuesByAttrib(self, attribute: str) -> list[str]:
        """Returns the list of values that have a particular attribute."""

        if self._options_cls is TextFSMOptions:
            valid = _BuiltinValidOptions()
        else:
            valid = self._options_cls.ValidOptions()
        if attribute not in valid:
            raise ValueError(f"'{attribute}': Not a valid attribute.")

        if self._program is not None and self._NativeLazy():
            return self._program.values_by_attrib(attribute)

        return [value.name for value in self.values if attribute in value.OptionNames()]


# Methods and attributes that, when overridden on a subclass or instance, must
# run as Python code.
_ORIG_PARSE_HOOKS = tuple(
    (name, getattr(TextFSM, name))
    for name in (
        "_Parse",
        "_ParseFSMVariables",
        "_ParseFSMState",
        "_ValidateFSM",
        "_ValidateOptions",
        "comment_regex",
        "state_name_re",
    )
)
_ORIG_RUN_HOOKS = tuple(
    (name, getattr(TextFSM, name))
    for name in (
        "_CheckLine",
        "_CheckRule",
        "_AssignVar",
        "_Operations",
        "_AppendRecord",
        "_ClearRecord",
        "_ClearAllRecord",
        "_GetValue",
    )
)
_ORIG_HEADER_HOOKS = tuple((name, getattr(TextFSM, name)) for name in ("header", "_GetHeader"))
_RUN_HOOK_NAMES = frozenset(name for name, _ in _ORIG_RUN_HOOKS)
_HEADER_HOOK_NAMES = frozenset(name for name, _ in _ORIG_HEADER_HOOKS)


def _CanParse(cls: type) -> bool:
    """True if template parsing hooks match TextFSM verbatim."""
    return all(getattr(cls, name, None) is orig for name, orig in _ORIG_PARSE_HOOKS)


def _CanRun(fsm: TextFSM) -> bool:
    """True if runtime FSM hooks on class and instance match TextFSM verbatim."""
    cls = type(fsm)
    return all(
        getattr(cls, name, None) is orig for name, orig in _ORIG_RUN_HOOKS
    ) and _RUN_HOOK_NAMES.isdisjoint(fsm.__dict__)


def _CanFastHeader(fsm: TextFSM) -> bool:
    """True if header/GetHeader on class and instance match TextFSM verbatim."""
    cls = type(fsm)
    return all(
        getattr(cls, name, None) is orig for name, orig in _ORIG_HEADER_HOOKS
    ) and _HEADER_HOOK_NAMES.isdisjoint(fsm.__dict__)


_BUILTIN_VALID_OPTIONS: tuple[dict[str, Any], frozenset[str]] | None = None


def _BuiltinValidOptions() -> frozenset[str]:
    """TextFSMOptions.ValidOptions(), recomputed if the class changes."""
    global _BUILTIN_VALID_OPTIONS
    current = vars(TextFSMOptions)
    cached = _BUILTIN_VALID_OPTIONS
    if cached is not None and cached[0] == current:
        return cached[1]
    snapshot = dict(current)
    valid = frozenset(TextFSMOptions.ValidOptions())
    _BUILTIN_VALID_OPTIONS = (snapshot, valid)
    return valid


def _ValuesMatchSnapshot(
    values: list[TextFSMValue],
    values_snap: tuple[Any, ...],
) -> bool:
    """Return True if all Value objects still match the materialised snapshot."""
    for a, (b, name, regex, opts, compiled) in zip(values, values_snap):
        if (
            a is not b
            or a.name != name
            or a.regex != regex
            or len(a.options) != len(opts)
            or getattr(a, "compiled_regex", None) is not compiled
        ):
            return False
        if any(opt_a is not opt_b for opt_a, opt_b in zip(a.options, opts)):
            return False
    return True


def _RuleMatchesSnapshot(rule: TextFSMRule, snap: tuple[Any, ...]) -> bool:
    """Return True if a Rule and its regex_obj still match the snapshot."""
    b, regex, regex_obj, line_op, record_op, new_state, line_num = snap
    if (
        rule is not b
        or rule.regex != regex
        or regex_obj is None
        or rule.regex_obj is not regex_obj
        or regex_obj.__dict__.get("pattern") != regex
    ):
        return False
    if "regex" in regex_obj.__dict__ and regex_obj.regex.pattern != regex:
        return False
    return (
        rule.line_op == line_op
        and rule.record_op == record_op
        and rule.new_state == new_state
        and rule.line_num == line_num
    )


def _StatesMatchSnapshot(
    states: dict[str, list[TextFSMRule]],
    rules_snap: tuple[Any, ...],
) -> bool:
    """Return True if all states and their rules still match the snapshot."""
    for name, rule_list, rules in rules_snap:
        if states.get(name) is not rule_list or len(rule_list) != len(rules):
            return False
        if any(not _RuleMatchesSnapshot(a, snap) for a, snap in zip(rule_list, rules)):
            return False
    return True


def _CollectMachineState(
    values: list[TextFSMValue],
    slots: list[tuple[int | None, int | None]],
) -> list[tuple[Any, Any, Any]] | None:
    """Collect (value, filldown_mem, list_acc) tuples from Python Value objects."""
    state: list[tuple[Any, Any, Any]] = []
    for value, (filldown, listopt) in zip(values, slots):
        try:
            mem = (
                cast("TextFSMOptions.Filldown", value.options[filldown])._myvar
                if filldown is not None
                else None
            )
            acc = (
                cast("TextFSMOptions.List", value.options[listopt])._value
                if listopt is not None
                else []
            )
        except (AttributeError, IndexError):
            return None
        state.append((value.value, mem, acc))
    return state


def _ExportMachineState(
    machine: _core.Machine,
    values: list[TextFSMValue],
    slots: list[tuple[int | None, int | None]],
) -> None:
    """Copies the Rust runtime state into the Python Value objects."""
    for value, (filldown, listopt), (val, mem, acc) in zip(
        values,
        slots,
        machine.export_values(),
    ):
        value.value = val
        if filldown is not None:
            cast("TextFSMOptions.Filldown", value.options[filldown])._myvar = mem
        if listopt is not None:
            cast("TextFSMOptions.List", value.options[listopt])._value = acc


def main(argv: list[str] | None = None) -> int | None:
    """Validate text parsed with FSM or validate an FSM via command line."""

    if argv is None:
        argv = sys.argv

    help_msg = "%s [--help] template [input_file [output_file]]\n" % argv[0]

    try:
        opts, args = getopt.getopt(argv[1:], "h", ["help"])
    except getopt.error as exc:
        raise UsageError(exc) from exc

    for opt, _ in opts:
        if opt in ("-h", "--help"):
            print(__doc__)
            print(help_msg)
            return 0

    if not args or len(args) > 4:
        raise UsageError("Invalid arguments.")

    # If we have an argument, parse content of file and display as a template.
    # Template displayed will match input template, minus any comment lines.
    result = ""
    with open(args[0]) as template:
        fsm = TextFSM(template)
        print("FSM Template:\n%s\n" % fsm)

        if len(args) > 1:
            # Second argument is file with example cli input.
            # Prints parsed tabular result.
            with open(args[1]) as f:
                cli_input = f.read()

            table = fsm.ParseText(cli_input)
            print("FSM Table:")
            result = str(fsm.header) + "\n"
            for line in table:
                result += str(line) + "\n"
            print(result, end="")

    if len(args) > 2:
        # Compare tabular result with data in third file argument.
        # Exit value indicates if processed data matched expected result.
        with open(args[2]) as f:
            ref_table = f.read()

        if ref_table != result:
            print("Data mis-match!")
            return 1
        print("Data match!")
    return None


if __name__ == "__main__":
    try:
        sys.exit(main())
    except UsageError as err:
        print(err, file=sys.stderr)
        print("For help use --help", file=sys.stderr)
        sys.exit(2)
    except (OSError, TextFSMError, TextFSMTemplateError) as err:
        print(err, file=sys.stderr)
        sys.exit(2)
