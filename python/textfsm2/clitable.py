#!/usr/bin/python
#
# Copyright 2022 Google Inc. All Rights Reserved.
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

"""TCLI Table - CLI data in TextTable format.

Class that reads CLI output and parses into tabular format.

Supports the use of index files to map TextFSM templates to device/command
output combinations and store the data in a TextTable.

Is the glue between an automated command scraping program (such as RANCID) and
the TextFSM output parser.
"""

import copy
import os
import re
import threading
from collections.abc import Callable, Iterable
from typing import IO, Any, ClassVar

import textfsm2 as textfsm
from textfsm2 import texttable

_LITERAL_INDEX_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _BuildHeaderIndex(header_keys: list[Any]) -> dict[str, int] | None:
    """Return a name -> column index map if every header key is a unique str."""
    col_index: dict[str, int] = {}
    for i, name in enumerate(header_keys):
        if type(name) is not str or name in col_index:
            return None
        col_index[name] = i
    return col_index


def _ExtractCompiledRow(
    row: Any,
    header_keys: list[Any],
) -> tuple[int | None, tuple[re.Pattern[str] | None, ...]] | None:
    """Extract (row_num, patterns) from a plain compiled Row, or None."""
    if type(row) is not texttable.Row or row._keys != header_keys:
        return None
    re_pattern_type = re.Pattern
    pats: list[re.Pattern[str] | None] = []
    for cell in row._values:
        if not cell:
            pats.append(None)
        elif type(cell) is re_pattern_type:
            pats.append(cell)
        else:
            return None
    return (row.row, tuple(pats))


def _BuildColumnBuckets(
    rows: list[tuple[int | None, tuple[re.Pattern[str] | None, ...]]],
    num_cols: int,
) -> dict[
    int,
    tuple[
        dict[str, list[int]],
        list[int],
        dict[str, list[tuple[int | None, tuple[re.Pattern[str] | None, ...]]]],
    ],
]:
    """Group row indices by literal prefix pattern for each indexable column."""
    indexed_cols: dict[
        int,
        tuple[
            dict[str, list[int]],
            list[int],
            dict[str, list[tuple[int | None, tuple[re.Pattern[str] | None, ...]]]],
        ],
    ] = {}
    for ci in range(num_cols):
        lit_buckets: dict[str, list[int]] = {}
        wild_rows: list[int] = []
        for idx, (_, row_pats) in enumerate(rows):
            pat = row_pats[ci]
            if pat is not None and _LITERAL_INDEX_RE.match(pat.pattern):
                lit_buckets.setdefault(pat.pattern, []).append(idx)
            else:
                wild_rows.append(idx)
        if len(lit_buckets) >= 2:
            indexed_cols[ci] = (lit_buckets, wild_rows, {})
    return indexed_cols


def _FastIndexMatches(
    fi: Any,
    version: int,
    table_list: list[Any],
    hdr: Any,
    hdr_rev: int | None,
) -> bool:
    """Return True if the cached fast index still matches the compiled table."""
    return (
        fi is not None
        and fi[0] == version
        and fi[1] is table_list
        and fi[2] == len(table_list)
        and fi[3] is hdr
        and fi[4] == hdr_rev
    )


def _RowMatchesGeneric(row: Any, items: list[tuple[Any, Any]]) -> bool:
    """Check whether a non-plain row matches all attribute items."""
    for key, value in items:
        if key in row.header and row[key] and not row[key].match(value):
            return False
    return True


def _RowMatchesPlain(row: texttable.Row, items: list[tuple[Any, Any]]) -> bool:
    """Check whether a plain Row matches all attribute items."""
    keys = row._keys
    index = row._index
    values = row._values
    for key, value in items:
        if key not in keys:
            continue
        i = index.get(key) if type(key) is str else None
        regex = values[i] if i is not None else row[key]
        if regex and not regex.match(value):
            return False
    return True


class Error(Exception):
    """Base class for errors."""


class IndexTableError(Error):
    """General IndexTable error."""


class CliTableError(Error):  # pylint: disable=g-bad-exception-name
    """General CliTable error."""


class IndexTable:
    """Class that reads and stores comma-separated values as a TextTable.

    Stores a compiled regexp of the value for efficient matching.

    Includes functions to preprocess Columns (both compiled and uncompiled).

    Attributes:
      index: TextTable, the index file parsed into a texttable.
      compiled: TextTable, the table but with compiled regexp for each field.
    """

    def __init__(
        self,
        preread: Callable[[str, Any], Any] | None = None,
        precompile: Callable[[str, Any], Any] | None = None,
        file_path: str | None = None,
    ) -> None:
        """Create new IndexTable object.

        Args:
          preread: func, Pre-processing, applied to each field as it is read.
          precompile: func, Pre-compilation, applied to each field before compiling.
          file_path: String, Location of file to use as input.
        """
        self.index: texttable.TextTable | None = None
        self.compiled: texttable.TextTable | None = None
        self._fast_index: Any = None
        self._fast_lock = threading.Lock()
        if file_path:
            self._index_file = file_path
            self._index_handle = open(self._index_file)
            self._ParseIndex(preread, precompile)

    def __del__(self) -> None:
        """Close index handle."""
        if hasattr(self, "_index_handle"):
            self._index_handle.close()

    def __len__(self) -> int:
        """Returns number of rows in table."""
        return self.index.size  # ty: ignore[missing-union-attribute]

    def __copy__(self) -> "IndexTable":
        """Returns a copy of an IndexTable object."""
        clone = IndexTable()
        if hasattr(self, "_index_file"):
            # pylint: disable=protected-access
            clone._index_file = self._index_file
            clone._index_handle = self._index_handle

        clone.index = self.index
        clone.compiled = self.compiled
        return clone

    def __deepcopy__(self, memodict: dict[int, Any] | None = None) -> "IndexTable":
        """Returns a deepcopy of an IndexTable object."""
        clone = IndexTable()
        if hasattr(self, "_index_file"):
            # pylint: disable=protected-access
            clone._index_file = copy.deepcopy(self._index_file)
            clone._index_handle = open(clone._index_file)

        clone.index = copy.deepcopy(self.index)
        clone.compiled = copy.deepcopy(self.compiled)
        return clone

    def _ParseIndex(
        self,
        preread: Callable[[str, Any], Any] | None,
        precompile: Callable[[str, Any], Any] | None,
    ) -> None:
        """Reads index file and stores entries in TextTable.

        For optimisation reasons, a second table is created with compiled entries.

        Args:
          preread: func, Pre-processing, applied to each field as it is read.
          precompile: func, Pre-compilation, applied to each field before compiling.

        Raises:
          IndexTableError: If the column headers has illegal column labels.
        """
        self.index = texttable.TextTable()
        self._fast_index = None
        self.index.CsvToTable(self._index_handle)

        if preread:
            for row in self.index:
                for col in row.header:
                    row[col] = preread(col, row[col])

        self.compiled = copy.deepcopy(self.index)

        for row in self.compiled:
            for col in row.header:
                if precompile:
                    row[col] = precompile(col, row[col])
                if row[col]:
                    row[col] = re.compile(row[col])

    def GetRowMatch(self, attributes: Any) -> int | None:
        """Returns the row number that matches the supplied attributes."""
        if type(attributes) is dict and type(self.compiled) is texttable.TextTable:
            return self._GetRowMatchFast(attributes)
        for row in self.compiled:  # ty: ignore[not-iterable]
            try:
                for key in attributes:
                    # Silently skip attributes not present in the index file.
                    # pylint: disable=E1103
                    if key in row.header and row[key] and not row[key].match(attributes[key]):
                        # This line does not match, so break and try next row.
                        raise StopIteration()
                return row.row
            except StopIteration:
                pass
        return 0

    def _BuildFastIndex(self) -> Any:
        """Builds a column-bucket index over compiled plain Rows (textfsm2)."""
        compiled = self.compiled
        if type(compiled) is not texttable.TextTable:
            return None
        version = compiled._version
        table_list = compiled._table
        if not table_list or type(table_list[0]) is not texttable.Row:
            return None
        hdr = table_list[0]
        hdr_rev = hdr._rev
        header_keys = list(hdr)
        if not header_keys:
            return None
        col_index = _BuildHeaderIndex(header_keys)
        if col_index is None:
            return None

        rows: list[tuple[int | None, tuple[re.Pattern[str] | None, ...]]] = []
        for row in table_list[1:]:
            extracted = _ExtractCompiledRow(row, header_keys)
            if extracted is None:
                return None
            rows.append(extracted)

        indexed_cols = _BuildColumnBuckets(rows, len(header_keys))

        if compiled._version != version or compiled._table is not table_list or hdr._rev != hdr_rev:
            return None
        return (
            version,
            table_list,
            len(table_list),
            hdr,
            hdr_rev,
            col_index,
            rows,
            indexed_cols,
        )

    def _GetFastLock(self) -> threading.Lock:
        """Return the per-instance lock protecting the fast index cache."""
        lock = self.__dict__.get("_fast_lock")
        if lock is None:
            lock = self.__dict__.setdefault("_fast_lock", threading.Lock())
        return lock

    def _RefreshFastIndex(self, compiled: texttable.TextTable) -> Any:
        """Rebuild and cache the fast index under the lock if still stale."""
        with self._GetFastLock():
            table_list = compiled._table
            hdr = table_list[0] if table_list else None
            hdr_rev = hdr._rev if type(hdr) is texttable.Row else None
            fi = self._fast_index
            if not _FastIndexMatches(fi, compiled._version, table_list, hdr, hdr_rev):
                fi = self._BuildFastIndex()
                self._fast_index = fi
            return fi

    def _ResolveColumnBucket(
        self,
        col_entry: tuple[
            dict[str, list[int]],
            list[int],
            dict[str, list[tuple[int | None, tuple[re.Pattern[str] | None, ...]]]],
        ],
        rows: list[tuple[int | None, tuple[re.Pattern[str] | None, ...]]],
        val: str,
    ) -> list[tuple[int | None, tuple[re.Pattern[str] | None, ...]]]:
        """Compute and cache the candidate rows for ``val`` on an indexed column."""
        lit_buckets, wild_rows, resolved_cache = col_entry
        idxs = list(wild_rows)
        for lit, row_idxs in lit_buckets.items():
            if val.startswith(lit):
                idxs.extend(row_idxs)
        idxs.sort()
        bucket = [rows[i] for i in idxs]
        with self._GetFastLock():
            existing = resolved_cache.get(val)
            if existing is not None:
                return existing
            if len(resolved_cache) > 2048:
                resolved_cache.clear()
            resolved_cache[val] = bucket
        return bucket

    def _SelectFastCandidates(
        self,
        rows: list[tuple[int | None, tuple[re.Pattern[str] | None, ...]]],
        indexed_cols: dict[
            int,
            tuple[
                dict[str, list[int]],
                list[int],
                dict[str, list[tuple[int | None, tuple[re.Pattern[str] | None, ...]]]],
            ],
        ],
        active: list[tuple[int, str]],
    ) -> list[tuple[int | None, tuple[re.Pattern[str] | None, ...]]]:
        """Pick the narrowest indexed column bucket for the active attributes."""
        candidates = rows
        for ci, val in active:
            col_entry = indexed_cols.get(ci)
            if col_entry is None:
                continue
            bucket = col_entry[2].get(val)
            if bucket is None:
                bucket = self._ResolveColumnBucket(col_entry, rows, val)
            if len(bucket) < len(candidates):
                candidates = bucket
        return candidates

    def _MatchFastRows(self, fi: Any, attributes: dict[str, str]) -> int | None:
        """Match ``attributes`` against a validated fast-index snapshot."""
        _, _, _, _, _, col_index, rows, indexed_cols = fi
        active = [(col_index[k], v) for k, v in attributes.items() if k in col_index]
        if not active:
            return rows[0][0] if rows else 0
        candidates = self._SelectFastCandidates(rows, indexed_cols, active)
        for row_num, pats in candidates:
            for ci, val in active:
                pat = pats[ci]
                if pat is not None and pat.match(val) is None:
                    break
            else:
                return row_num
        return 0

    def _GetRowMatchFallback(self, attributes: dict[Any, Any]) -> int | None:
        """Linear fallback scan for non-str attributes or custom Row subclasses."""
        items = list(attributes.items())
        row_cls = texttable.Row
        for row in self.compiled:  # ty: ignore[not-iterable]
            matched = (
                _RowMatchesPlain(row, items)
                if type(row) is row_cls
                else _RowMatchesGeneric(row, items)
            )
            if matched:
                return row.row
        return 0

    def _GetRowMatchFast(self, attributes: dict[Any, Any]) -> int | None:
        """GetRowMatch for plain dict attributes and plain Rows (textfsm2).

        Same iteration and the same checks, in the same order, as the generic
        loop, minus the generic Row.__getitem__ dispatch (which dominated the
        cost of every ntc-templates lookup).
        """
        compiled = self.compiled
        if type(compiled) is texttable.TextTable and all(
            type(k) is str and type(v) is str for k, v in attributes.items()
        ):
            table_list = compiled._table
            hdr = table_list[0] if table_list else None
            hdr_rev = hdr._rev if type(hdr) is texttable.Row else None
            fi = self._fast_index
            if not _FastIndexMatches(fi, compiled._version, table_list, hdr, hdr_rev):
                fi = self._RefreshFastIndex(compiled)
            if fi is not None:
                return self._MatchFastRows(fi, attributes)

        return self._GetRowMatchFallback(attributes)


class CliTable(texttable.TextTable):
    """Class that reads CLI output and parses into tabular format.

    Reads an index file and uses it to map command strings to templates. It then
    uses TextFSM to parse the command output (raw) into a tabular format.

    The superkey is the set of columns that contain data that uniquely defines the
    row, the key is the row number otherwise. This is typically gathered from the
    templates 'Key' value but is extensible.

    Attributes:
      raw: String, Unparsed command string from device/command.
      index_file: String, file where template/command mappings reside.
      template_dir: String, directory where index file and templates reside.
    """

    # Parse each template index only once across all instances.
    # Without this, the regexes are parsed at every call to CliTable().
    _lock = threading.RLock()
    INDEX: ClassVar[dict[str, IndexTable]] = {}
    # Shadows TextTable.index() with the IndexTable (upstream API).
    index: IndexTable  # ty: ignore[incompatible-attribute-override]

    def synchronised(func: Callable[..., Any]) -> Callable[..., Any]:
        """Synchronisation decorator."""

        # pylint: disable=E0213
        def Wrapper(main_obj: "CliTable", *args: Any, **kwargs: Any) -> Any:
            """Acquire the instance lock around the wrapped method call."""
            main_obj._lock.acquire()  # pylint: disable=W0212
            try:
                return func(main_obj, *args, **kwargs)  # pylint: disable=E1102
            finally:
                main_obj._lock.release()  # pylint: disable=W0212

        return Wrapper

    @synchronised
    def __init__(self, index_file: str | None = None, template_dir: str | None = None) -> None:
        """Create new CLiTable object.

        Args:
          index_file: String, file where template/command mappings reside.
          template_dir: String, directory where index file and templates reside.
        """
        # pylint: disable=E1002
        super().__init__()
        self._keys = set()
        self.raw = None
        self.index_file = index_file
        self.template_dir = template_dir
        if index_file:
            self.ReadIndex(index_file)

    def ReadIndex(self, index_file: str | None = None) -> None:
        """Reads the IndexTable index file of commands and templates.

        Args:
          index_file: String, file where template/command mappings reside.

        Raises:
          CliTableError: A template column was not found in the table.
        """

        self.index_file = index_file or self.index_file
        fullpath = os.path.join(self.template_dir, self.index_file)  # ty: ignore[no-matching-overload]
        with self._lock:
            if self.index_file and fullpath not in self.INDEX:
                self.index = IndexTable(self._PreParse, self._PreCompile, fullpath)
                self.INDEX[fullpath] = self.index
            else:
                self.index = self.INDEX[fullpath]

        # Does the IndexTable have the right columns.
        if "Template" not in self.index.index.header:  # pylint: disable=E1103  # ty: ignore[missing-union-attribute]
            raise CliTableError("Index file does not have 'Template' column.")

    def _TemplateNamesToFiles(self, template_str: str | Iterable[str]) -> list[IO[str]]:
        """Parses a string or a list of templates into a list of file handles."""

        # google/textfsm#164: also accept the names as a list.
        if isinstance(template_str, str):
            template_list = template_str.split(":")
        else:
            template_list = list(template_str)
        template_files: list[IO[str]] = []

        try:
            for tmplt in template_list:
                template_files.append(open(os.path.join(self.template_dir, tmplt)))  # ty: ignore[no-matching-overload]
        except:
            for tmplt in template_files:
                tmplt.close()
            raise

        return template_files

    def ParseCmd(
        self,
        cmd_input: str,
        attributes: Any = None,
        templates: str | Iterable[str] | None = None,
    ) -> None:
        """Creates a TextTable table of values from cmd_input string.

        Parses command output with template/s. If more than one template is found
        subsequent tables are merged if keys match (dropped otherwise).

        Args:
          cmd_input: String, Device/command response.
          attributes: Dict, attribute that further refine matching template.
          templates: Template names to parse with, either as a list or as a single
            string with the names separated by ':'. If None, uses index

        Raises:
          CliTableError: A template was not found for the given command.
        """
        # Store raw command data within the object.
        self.raw = cmd_input

        if not templates:
            # Find template in template index.
            if row_idx := self.index.GetRowMatch(attributes):
                templates = self.index.index[row_idx]["Template"]  # ty: ignore[not-subscriptable]
            else:
                raise CliTableError(
                    f'No template found for attributes: "{attributes}"',
                )

        template_files = self._TemplateNamesToFiles(templates)

        try:
            # Re-initialise the table.
            self.Reset()
            self._keys = set()
            table = self._ParseCmdItem(self.raw, template_file=template_files[0])
            if (
                type(self)._ParseCmdItem is CliTable._ParseCmdItem
                and type(self).table is CliTable.table
                and type(table) is texttable.TextTable
            ):
                # textfsm2: the table was just built by _ParseCmdItem and nothing
                # else references it, so adopt its rows instead of deep-copying them
                # (which is all the `table` setter adds). The result is the same.
                self.Reset()
                self._table = table._table
                for row in self:
                    row.table = self
            else:
                self.table = table

            # Add additional columns from any additional tables.
            for tmplt in template_files[1:]:
                self.extend(
                    self._ParseCmdItem(self.raw, template_file=tmplt),
                    set(self._keys),
                )
        finally:
            for f in template_files:
                f.close()

    def _ParseCmdItem(
        self, cmd_input: str, template_file: IO[str] | None = None
    ) -> texttable.TextTable:
        """Creates Texttable with output of command.

        Args:
          cmd_input: String, Device response.
          template_file: File object, template to parse with.

        Returns:
          TextTable containing command output.

        Raises:
          CliTableError: A template was not found for the given command.
        """
        # Build FSM machine from the template.
        fsm = textfsm.TextFSM(template_file)  # ty: ignore[invalid-argument-type]

        if not self._keys:
            self._keys = set(fsm.GetValuesByAttrib("Key"))

        # Pass raw data through FSM.
        table = texttable.TextTable()
        table.header = fsm.header

        # Fill TextTable from record entries.
        for record in fsm.ParseText(cmd_input):
            table.Append(record)
        return table

    def _PreParse(self, key: str, value: Any) -> Any:
        """Executed against each field of each row read from index table."""
        if key == "Command":
            return re.sub(r"(\[\[.+?\]\])", self._Completion, value)
        return value

    def _PreCompile(self, key: str, value: Any) -> Any:
        """Executed against each field of each row before compiling as regexp."""
        return None if key == "Template" else value

    def _Completion(self, match: re.Match[str]) -> str:
        r"""Replaces double square brackets with variable length completion.

        Completion cannot be mixed with regexp matching or '\' characters
        i.e. '[[(\n)]] would become (\(n)?)?.'

        Args:
          match: A regex Match() object.

        Returns:
          String of the format '(a(b(c(d)?)?)?)?'.
        """
        # Strip the outer '[[' & ']]' and replace with ()? regexp pattern.
        word = str(match.group())[2:-2]
        return "(" + ("(").join(word) + ")?" * len(word)

    def LabelValueTable(self, keys: list[Any] | None = None) -> str:  # ty: ignore[lost-keyword-for-regular-parameter]
        """Return LabelValue with FSM derived keys."""
        keys = keys or self.superkey
        # pylint: disable=E1002
        return super().LabelValueTable(keys)

    # pylint: disable=W0622
    def sort(
        self,
        cmp: Callable[[Any, Any], int] | None = None,
        key: Callable[[Any], Any] | None = None,
        reverse: bool = False,
    ) -> None:
        """Overrides sort func to use the KeyValue for the key."""
        if not key and self._keys:
            key = self.KeyValue
        super().sort(cmp=cmp, key=key, reverse=reverse)

    # pylint: enable=W0622

    def AddKeys(self, key_list: Iterable[Any]) -> None:
        """Mark additional columns as being part of the superkey.

        Supplements the Keys already extracted from the FSM template.
        Useful when adding new columns to existing tables.
        Note: This will impact attempts to further 'extend' the table as the
        superkey must be common between tables for successful extension.

        Args:
          key_list: list of header entries to be included in the superkey.

        Raises:
          KeyError: If any entry in list is not a valid header entry.
        """

        for keyname in key_list:
            if keyname not in self.header:
                raise KeyError(f"'{keyname}'")

        self._keys = self._keys.union(set(key_list))

    @property
    def superkey(self) -> list[Any]:
        """Returns a set of column names that together constitute the superkey."""
        return [header for header in self.header if header in self._keys]

    def KeyValue(self, row: Any = None) -> list[Any]:
        """Returns the super key value for the row."""
        if not row:
            # If we are inside an iterator use current row iteration.
            row = self[self._iterator] if self._iterator else self.row
        # If no superkey then use row number.
        if not self.superkey:
            return [f"{row.row}"]

        return [row[header] for header in self.header if header in self.superkey]
