#!/usr/bin/python
#
# Copyright 2012 Google Inc. All Rights Reserved.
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

"""A module to represent and manipulate tabular text data.

A table of rows, indexed on row number. Each row is a ordered dictionary of row
elements that maintains knowledge of the parent table and column headings.

Tables can be created from CSV input and in-turn supports a number of display
formats such as CSV and variable sized and justified rows.
"""

import copy
import functools
import textwrap
from collections.abc import Callable, Collection, Iterable, Iterator
from typing import IO, Any

from textfsm2 import terminal


class Error(Exception):
    """Base class for errors."""


class TableError(Error):
    """Error in TextTable."""


def _ConvertNonStrCell(value: Any) -> str | list[str]:
    """Convert a non-str cell value (list/tuple or scalar) to string(s)."""
    if isinstance(value, (list, tuple)):
        return [v if type(v) is str else str(v) for v in value]
    return str(value)


def _ConvertCell(value: Any) -> str | list[str]:
    """Convert a cell value (str, list/tuple, or scalar) to string(s)."""
    return value if type(value) is str else _ConvertNonStrCell(value)


def _ScaleWrappedColumns(
    largest: dict[Any, int],
    smallest: dict[Any, int],
    multi_word: list[Any],
    width: int,
    min_total_width: int,
) -> None:
    """Distribute spare width proportionally across wrapped columns in place."""
    # Find how much space is left over for the wrapped columns to use.
    # Also find how much space we would need if they were not wrapped.
    # These are 'spare_width' and 'desired_width' respectively.
    desired_width = 0
    spare_width = width - min_total_width
    for key in multi_word:
        spare_width += smallest[key]
        desired_width += largest[key]

    # Scale up the space we give each wrapped column.
    # Proportional to its size relative to 'desired_width' for all columns.
    # Rinse and repeat if we changed the wrap list in this iteration.
    # Once done we will have a list of columns that definitely need wrapping.
    done = False
    while not done:
        done = True
        for key in multi_word:
            # If we scale past the desired width for this particular column,
            # then give it its desired width and remove it from the wrapped list.
            scaled = round((largest[key] / float(desired_width)) * spare_width)
            if largest[key] <= scaled:
                smallest[key] = largest[key]
                multi_word.remove(key)
                spare_width -= smallest[key]
                desired_width -= largest[key]
                done = False
            # If we scale below the minimum width for this particular column,
            # then leave it at its minimum and remove it from the wrapped list.
            elif smallest[key] >= scaled:
                multi_word.remove(key)
                spare_width -= smallest[key]
                desired_width -= largest[key]
                done = False

    # Repeat the scaling algorithm with the final wrap list.
    # This time we assign the extra column space by increasing 'smallest'.
    for key in multi_word:
        smallest[key] = round((largest[key] / float(desired_width)) * spare_width)


def _AssembleWrappedLines(
    cols: list[Any],
    result_dict: dict[Any, list[str]],
    smallest: dict[Any, int],
    row_count: int,
) -> list[str]:
    """Assemble justified column cells across ``row_count`` wrapped lines."""
    lines: list[str] = []
    for row_idx in range(row_count):
        for key in cols:
            col_lines = result_dict[key]
            lines.append(col_lines[row_idx] if row_idx < len(col_lines) else " " * smallest[key])
        lines.append("\n")
    return lines


def _freeze(val: Any) -> Any:
    """A hashable stand-in for a cell value, for indexing rows by key.

    google/textfsm#161: List values become tuples (recursively) and dicts become
    sorted tuples of items, so `TextTable.extend` can look rows up by key.
    """
    if isinstance(val, list):
        return tuple(_freeze(v) for v in val)
    if isinstance(val, dict):
        return tuple(sorted((k, _freeze(v)) for k, v in val.items()))
    return val


class Row(dict):
    """Represents a table row. We implement this as an ordered dictionary.

    The order is the chronological order of data insertion. Methods are supplied
    to make it behave like a regular dict() and list().

    Attributes:
      color: Colour spec of this row.
      header: List of row's headers.
      row: int, the row number in the container table. 0 is the header row.
      table: A TextTable(), the associated container table.
      values: List of row's values.
    """

    _rev: int = 0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialise an empty Row."""
        super().__init__(*args, **kwargs)
        self._keys: list[Any] = []
        self._values: list[Any] = []
        self.row: int | None = None
        self.table: TextTable | None = None
        self._color: list[str] | None = None
        self._index: dict[Any, int] = {}
        self._rev = 0

    def _BuildIndex(self) -> None:
        """Recreate the key index."""
        self._index = {k: i for i, k in enumerate(self._keys)}

    def _BumpRevision(self) -> None:
        """Advance the row revision and invalidate parent table caches."""
        self._rev += 1
        table = self.table
        if table is not None:
            table._version += 1
            if self.row == 0:
                table._header_cache = None

    def __getitem__(self, column: Any) -> Any:
        """Support for [] notation.

        Args:
          column: Tuple of column names, or a (str) column name, or positional
            column number, 0-indexed.

        Returns:
          A list or string with column value(s).

        Raises:
          IndexError: The given column(s) were not found.
        """
        if type(column) is str:
            idx = self._index.get(column)
            if idx is not None:
                return self._values[idx]
            raise IndexError(f'No such column "{column}" in row.')

        if type(column) is int:
            idx = self._index.get(column)
            if idx is not None:
                return self._values[idx]
            try:
                return self._values[column]
            except IndexError:
                raise IndexError(f'No such column "{column}" in row.') from None

        if isinstance(column, (list, tuple)):
            return [self[col] for col in column]

        try:
            return self._values[self._index[column]]
        except (KeyError, TypeError, ValueError):
            pass

        # Perhaps we have a range like '1', ':-1' or '1:'.
        try:
            return self._values[column]
        except (IndexError, TypeError):
            pass

        raise IndexError(f'No such column "{column}" in row.')

    def __contains__(self, value: object) -> bool:
        """Return whether ``value`` is present in the row's values."""
        return value in self._values

    def __setitem__(self, column: Any, value: Any) -> None:
        """Assign ``value`` to ``column``, appending the column if new."""
        keys = self._keys
        if type(column) is str and type(self).__len__ is Row.__len__:
            # Fast path (textfsm2): for str keys list.index() finds the same first
            # match as the loop below, and the index can be extended in place
            # instead of rebuilt when it is in sync with the keys.
            try:
                self._values[keys.index(column)] = value
                self._BumpRevision()
                return
            except ValueError:
                pass
            keys.append(column)
            self._values.append(value)
            if len(self._index) == len(keys) - 1 and column not in self._index:
                self._index[column] = len(keys) - 1
            else:
                self._BuildIndex()
            self._BumpRevision()
            return
        for i in range(len(self)):
            if self._keys[i] == column:
                self._values[i] = value
                self._BumpRevision()
                return
        # No column found, add a new one.
        self._keys.append(column)
        self._values.append(value)
        try:
            self._BuildIndex()
        finally:
            self._BumpRevision()

    def __iter__(self) -> Iterator[Any]:
        """Iterate over the row's values in column order."""
        return iter(self._values)

    def __len__(self) -> int:
        """Return the number of columns in the row."""
        return len(self._keys)

    def __str__(self) -> str:
        """Format the row's values as fixed-width columns."""
        return "".join(f"{v!s:>12}  " for v in self._values) + "\n"

    def __repr__(self) -> str:
        """Return the string representation of the Row."""
        return f"{self.__class__.__name__}({str(self)!r})"

    def get(self, column: Any, default_value: Any = None) -> Any:
        """Get an item from the Row by column name.

        Args:
          column: Tuple of column names, or a (str) column name, or positional
            column number, 0-indexed.
          default_value: The value to use if the key is not found.

        Returns:
          A list or string with column value(s) or default_value if not found.
        """
        if type(column) is str:
            idx = self._index.get(column)
            return self._values[idx] if idx is not None else default_value

        if isinstance(column, (list, tuple)):
            return [self.get(col, default_value) for col in column]
        # Perhaps we have a range like '1', ':-1' or '1:'.
        try:
            return self._values[column]
        except (IndexError, TypeError):
            pass
        try:
            return self[column]
        except IndexError:
            return default_value

    def index(self, column: Any) -> int:  # pylint: disable=invalid-name
        """Fetches the column number (0 indexed).

        Args:
          column: A string, column to fetch the index of.

        Returns:
          An int, the row index number.

        Raises:
          ValueError: The specified column was not found.
        """
        try:
            return self._keys.index(column)
        except ValueError as exc:
            raise ValueError(f'Column "{column}" not found.') from exc

    def iterkeys(self) -> Iterator[Any]:  # pylint: disable=invalid-name
        """Iterate over the row's column names."""
        return iter(self._keys)

    def items(self) -> list[tuple[Any, Any]]:  # ty: ignore[incompatible-method-override]
        """Return a list of ``(column, value)`` pairs in column order."""
        # TODO(harro): self.get(k) should work here but didn't ?
        return [(k, self[k]) for k in self._keys]

    def _GetValues(self) -> list[Any]:
        """Return the row's values."""
        return self._values

    def _GetHeader(self) -> list[Any]:
        """Return the row's header."""
        return self._keys

    def _SetHeader(self, values: Collection[Any]) -> None:
        """Set the row's header from a list."""
        if self._values and len(values) != len(self._values):
            raise ValueError("Header values not equal to existing data width.")
        if not self._values:
            for _ in range(len(values)):
                self._values.append(None)
        self._keys = list(values)
        try:
            self._BuildIndex()
        finally:
            self._BumpRevision()

    def _SetColour(self, value_list: Iterable[str] | None) -> None:
        """Sets row's colour attributes to a list of values in terminal.SGR."""
        if value_list is None:
            self._color = None
            return
        colors = []
        for color in value_list:
            if color in terminal.SGR:
                colors.append(color)
            elif color in terminal.FG_COLOR_WORDS:
                colors += terminal.FG_COLOR_WORDS[color]
            elif color in terminal.BG_COLOR_WORDS:
                colors += terminal.BG_COLOR_WORDS[color]
            else:
                raise ValueError("Invalid colour specification.")
        self._color = list(set(colors))

    def _GetColour(self) -> list[str] | None:
        """Return a copy of the row's colour specification, or None."""
        return None if self._color is None else list(self._color)

    def _SetValuesFromDict(self, values: dict[Any, Any]) -> None:
        """Assign row values from a dict keyed by column header."""
        for key in self._keys:
            if key not in values:
                raise TypeError("Dictionary key mismatch with row.")
        for key in self._keys:
            self[key] = _ConvertCell(values[key])

    def _SetValuesFromList(self, values: list[Any] | tuple[Any, ...]) -> None:
        """Assign row values positionally from a list or tuple."""
        if len(values) != len(self._values):
            raise TypeError("Supplied list length != row length")
        out = self._values
        for index, value in enumerate(values):
            out[index] = value if type(value) is str else _ConvertNonStrCell(value)

    def _SetValues(self, values: Any) -> None:
        """Set values from supplied dictionary or list.

        Args:
          values: A Row, dict indexed by column name, or list.

        Raises:
          TypeError: Argument is not a list or dict, or list is not equal row
          length or dictionary keys don't match.
        """
        # Row with identical header can be copied directly.
        if isinstance(values, Row):
            if self._keys != values.header:
                raise TypeError("Attempt to append row with mismatched header.")
            self._values = copy.deepcopy(values.values)
        elif isinstance(values, dict):
            self._SetValuesFromDict(values)
        elif isinstance(values, (list, tuple)):
            self._SetValuesFromList(values)
        else:
            raise TypeError(
                f"Supplied argument must be Row, dict or list, not {type(values)}",
            )
        self._BumpRevision()

    def Insert(self, key: Any, value: Any, row_index: int) -> None:
        """Inserts new values at a specified offset.

        Args:
          key: string for header value.
          value: string for a data value.
          row_index: Offset into row for data.

        Raises:
          IndexError: If the offset is out of bands.
        """
        if row_index < 0:
            row_index += len(self)

        if not 0 <= row_index < len(self):
            raise IndexError(f'Index "{row_index}" is out of bounds.')

        new_row = Row()
        for idx in self.header:
            if self.index(idx) == row_index:
                new_row[key] = value
            new_row[idx] = self[idx]
        self._keys = new_row.header
        self._values = new_row.values
        del new_row
        self._BuildIndex()
        self._BumpRevision()

    color = property(_GetColour, _SetColour, doc="Colour spec of this row")
    header = property(_GetHeader, _SetHeader, doc="List of row's headers.")
    values = property(_GetValues, _SetValues, doc="List of row's values.")  # ty: ignore[incompatible-property-override]


class TextTable:
    """Class that provides data methods on a tabular format.

    Data is stored as a list of Row() objects. The first row is always present as
    the header row.

    Attributes:
      row_class: class, A class to use for the Row object.
      separator: str, field separator when printing table.
    """

    _version: int = 0
    _header_cache: tuple[Row, list[str], dict[str, int]] | None = None

    def __init__(self, row_class: type[Row] = Row) -> None:
        """Initialises a new table.

        Args:
          row_class: A class to use as the row object. This should be a subclass of
            this module's Row() class.
        """
        self.row_class = row_class
        self.separator = ", "
        self._row_index = 1
        self._table: list[Any] = [[]]
        self._iterator = 0
        self.Reset()

    def Reset(self) -> None:
        """Reset the table to an empty state."""
        self._row_index = 1
        # The header row is a placeholder list until a header is set.
        self._table: list[Any] = [[]]
        self._iterator = 0  # While loop row index
        self._version: int = getattr(self, "_version", 0) + 1
        self._header_cache: tuple[Row, list[str], dict[str, int]] | None = None

    def _CachedHeaderParts(self) -> tuple[list[str], dict[str, int]] | None:
        """Cached (keys, index) for plain Row headers with unique str names."""
        if not self._table:
            return None
        hdr = self._table[0]
        if type(hdr) is not Row:
            return None
        cache = self._header_cache
        # Compare against the live values rather than trusting _rev: the header's
        # .header and .values lists are public and can be mutated in place
        # without bumping it, and NewRow/Append must see what upstream's
        # uncached loop over the header row would see.
        live = hdr._values
        if (
            cache is not None
            and cache[0] is hdr
            and len(live) == len(cache[1])
            # Exact str only: other objects may compare equal to a cached name
            # (or raise from __eq__); those go through the uncached path.
            and all(type(v) is str for v in live)
            and cache[1] == live
        ):
            return cache[1], cache[2]
        keys = list(hdr)
        index: dict[str, int] = {}
        for i, key in enumerate(keys):
            if type(key) is not str or key in index:
                return None
            index[key] = i
        self._header_cache = (hdr, keys, index)
        return keys, index

    def __repr__(self) -> str:
        """Return the string representation of the TextTable."""
        return f"{self.__class__.__name__}({str(self)!r})"

    def __str__(self) -> str:
        """Displays table with pretty formatting."""
        return self.table

    def __incr__(self, incr: int = 1) -> None:
        """Advance the current row index by ``incr``."""
        self._SetRowIndex(self._row_index + incr)

    def __contains__(self, name: object) -> bool:
        """Whether the given column header name exists."""
        return name in self.header

    def __getitem__(self, row: Any) -> Any:
        """Fetches the given row number."""
        return self._table[row]

    def __iter__(self) -> Iterator[Any]:
        """Iterator that excludes the header row."""
        return next(self)

    def __next__(self) -> Iterator[Any]:
        """Yield each non-header row while preserving nested iteration state."""
        # Maintain a counter so a row can know what index it is.
        # Save the old value to support nested interations.
        old_iter = self._iterator
        try:
            for r in self._table[1:]:
                self._iterator = r.row
                yield r
        finally:
            # Recover the original index after loop termination or exit with break.
            self._iterator = old_iter

    def __add__(self, other: Iterable[Any]) -> "TextTable":
        """Merges two with identical columns."""

        new_table = copy.copy(self)
        for row in other:
            new_table.Append(row)

        return new_table

    def __copy__(self) -> "TextTable":
        """Copy table instance."""

        new_table = self.__class__()
        # pylint: disable=protected-access
        new_table._table = [copy.deepcopy(self.header)]
        for row in self[1:]:
            new_table.Append(row)
        return new_table

    def Filter(self, function: Callable[[Any], Any] | None = None) -> "TextTable":
        """Construct Textable from the rows of which the function returns true.

        Args:
          function: A function applied to each row which returns a bool. If function
            is None, all rows with empty column values are removed.

        Returns:
          A new TextTable()

        Raises:
          TableError: When an invalid row entry is Append()'d
        """

        def _Flat(x: Any) -> str:
            """Flatten nested string/list cell values into a single string."""
            return x if isinstance(x, str) else "".join(_Flat(y) for y in x)

        if function is None:

            def _NonEmpty(row: Any) -> bool:
                """Return whether the row has at least one non-empty value."""
                return bool(_Flat(row.values))

            function = _NonEmpty

        new_table = self.__class__()
        # pylint: disable=protected-access
        new_table._table = [copy.deepcopy(self.header)]
        for row in self:
            if function(row):
                new_table.Append(row)
        return new_table

    def Map(self, function: Callable[[Any], Any]) -> "TextTable":
        """Applies the function to every row in the table.

        Args:
          function: A function applied to each row.

        Returns:
          A new TextTable()

        Raises:
          TableError: When transform is not invalid row entry. The transform
                      must be compatible with Append().
        """
        new_table = self.__class__()
        # pylint: disable=protected-access
        new_table._table = [copy.deepcopy(self.header)]
        for row in self:
            if filtered_row := function(row):
                new_table.Append(filtered_row)
        return new_table

    # pylint: disable=W0622
    # pylint: disable=invalid-name
    def sort(
        self,
        cmp: Callable[[Any, Any], int] | None = None,
        key: Callable[[Any], Any] | None = None,
        reverse: bool = False,
    ) -> None:
        """Sorts rows in the texttable.

        Args:
          cmp: func, non default sort algorithm to use.
          key: func, applied to each element before sorting.
          reverse: bool, reverse order of sort.
        """

        def _DefaultKey(value: Any) -> list[Any]:
            """Default key func is to create a list of all fields."""
            result = []
            for key in self.header:
                # Try sorting as numerical value if possible. google/textfsm#158:
                # numbers sort before other values so that mixed columns (e.g.
                # '1500' and 'auto') and List values can still be compared.
                try:
                    result.append((0, float(value[key])))
                except (TypeError, ValueError):
                    result.append((1, value[key]))
            return result

        key = key or _DefaultKey
        # Exclude header by copying table.
        new_table = self._table[1:]

        if cmp is not None:
            key = functools.cmp_to_key(cmp)

        new_table.sort(key=key, reverse=reverse)

        # Regenerate the table with original header
        self._table = [self.header]
        self._table.extend(new_table)
        # Re-write the 'row' attribute of each row
        for index, row in enumerate(self._table):
            row.row = index
        self._version += 1

    # pylint: enable=W0622
    # pylint: enable=invalid-name

    def _ExtendByKeys(
        self,
        table: "TextTable",
        keys: Iterable[Any],
        extend_with: list[Any],
    ) -> None:
        """Copy ``extend_with`` columns from ``table`` matched on ``keys``."""
        # google/textfsm#161: index the other table by key once (first match
        # wins, as before) instead of scanning it for every row. List and dict
        # values are frozen into tuples so they can be dictionary keys.
        key_cols = tuple(keys)
        key_index: dict[tuple[Any, ...], Row] = {}
        for row2 in table:
            key = tuple(_freeze(row2[k]) for k in key_cols)
            if key not in key_index:
                key_index[key] = row2

        for row1 in self:
            row2 = key_index.get(tuple(_freeze(row1[k]) for k in key_cols))
            if row2 is None:
                continue
            for column in extend_with:
                row1[column] = row2[column]

    def extend(self, table: "TextTable", keys: Iterable[Any] | None = None) -> None:  # pylint: disable=invalid-name
        """Extends all rows in the texttable.

        The rows are extended with the new columns from the table.

        Args:
          table: A texttable, the table to extend this table by.
          keys: A set, the set of columns to use as the key. If None, the row index
            is used.

        Raises:
          IndexError: If key is not a valid column name.
        """
        if keys:
            for k in keys:
                if k not in self._Header():
                    raise IndexError(f"Unknown key: '{k}'")

        extend_with = [column for column in table.header if column not in self.header]

        if not extend_with:
            return

        for column in extend_with:
            self.AddColumn(column)

        if not keys:
            for row1, row2 in zip(self, table):
                for column in extend_with:
                    row1[column] = row2[column]
            return

        self._ExtendByKeys(table, keys, extend_with)

    def Remove(self, row: int) -> None:
        """Removes a row from the table.

        Args:
          row: int, the row number to delete. Must be >= 1, as the header cannot be
            removed.

        Raises:
          TableError: Attempt to remove nonexistent or header row.
        """
        if row == 0 or row > self.size:
            raise TableError("Attempt to remove header row")
        new_table = []
        # pylint: disable=E1103
        for t_row in self._table:
            if t_row.row != row:
                new_table.append(t_row)
                if t_row.row > row:
                    t_row.row -= 1
        self._table = new_table
        self._version += 1

    def _Header(self) -> Any:
        """Returns the header row."""
        return self._table[0]

    def _GetRow(self, columns: Iterable[Any] | None = None) -> Any:
        """Returns the current row as a tuple."""

        row = self._table[self._row_index]
        if columns:
            result = []
            for col in columns:
                if col not in self.header:
                    raise TableError(f"Column header {col} not known in table.")
                result.append(row[self.header.index(col)])
            row = result
        return row

    def _SetRow(self, new_values: Any, row: int = 0) -> None:
        """Sets the current row to new list.

        Args:
          new_values: List|dict of new values to insert into row.
          row: int, Row to insert values into.

        Raises:
          TableError: If number of new values is not equal to row size.
        """

        if not row:
            row = self._row_index

        if row > self.size:
            raise TableError(f"Entry {row} beyond table size {self.size}.")

        self._table[row].values = new_values

    def _SetHeader(self, new_values: Iterable[Any]) -> None:
        """Sets header of table to the given tuple.

        Args:
          new_values: Tuple of new header values.
        """
        row = self.row_class()
        row.row = 0
        for v in new_values:
            row[v] = v
        self._table[0] = row
        self._header_cache = None
        self._version += 1

    def _SetRowIndex(self, row: int) -> None:
        """Set the current 1-based row index."""
        if not row or row > self.size:
            raise TableError(f"Entry {row} beyond table size {self.size}.")
        self._row_index = row

    def _GetRowIndex(self) -> int:
        """Return the current 1-based row index."""
        return self._row_index

    def _GetSize(self) -> int:
        """Returns number of rows in table."""

        return len(self._table) - 1 if self._table else 0

    def _GetTable(self) -> str:
        """Returns table, with column headers and separators.

        Returns:
          The whole table including headers as a string. Each row is
          joined by a newline and each entry by self.separator.
        """
        # Avoid the global lookup cost on each iteration.
        lstr = str
        return "".join(f"{self.separator.join(lstr(v) for v in row)}\n" for row in self._table)

    def _SetTable(self, table: "TextTable") -> None:
        """Sets table, with column headers and separators."""
        if not isinstance(table, TextTable):
            raise TypeError("Not an instance of TextTable.")
        self.Reset()
        self._table = copy.deepcopy(table._table)  # pylint: disable=W0212
        # Point parent table of each row back ourselves.
        for row in self:
            row.table = self
        self._header_cache = None
        self._version += 1

    def _SmallestColSize(self, text: str) -> int:
        """Finds the largest indivisible word of a string.

        ...and thus the smallest possible column width that can contain that
        word unsplit over rows.

        Args:
          text: A string of text potentially consisting of words.

        Returns:
          Integer size of the largest single word in the text.
        """
        if not text:
            return 0
        stripped = terminal.StripAnsiText(text)
        return max((len(word) for word in stripped.split()), default=0)

    def _TextJustify(self, text: str, col_size: int) -> list[str]:
        """Formats text within column with white space padding.

        A single space is prefixed, and a number of spaces are added as a
        suffix such that the length of the resultant string equals the col_size.

        If the length of the text exceeds the column width available then it
        is split into words and returned as a list of string, each string
        contains one or more words padded to the column size.

        Args:
          text: String of text to format.
          col_size: integer size of column to pad out the text to.

        Returns:
          List of strings col_size in length.

        Raises:
          TableError: If col_size is too small to fit the words in the text.
        """
        result = []
        if "\n" in text:
            for paragraph in text.split("\n"):
                result.extend(self._TextJustify(paragraph, col_size))
            return result

        wrapper = textwrap.TextWrapper(
            width=col_size - 2,
            break_long_words=False,
            expand_tabs=False,
        )
        try:
            text_list = wrapper.wrap(text)
        except ValueError as exc:
            raise TableError("Field too small (minimum width: 3)") from exc

        if not text_list:
            return [" " * col_size]

        for current_line in text_list:
            stripped_len = len(terminal.StripAnsiText(current_line))
            ansi_color_adds = len(current_line) - stripped_len
            # +2 for white space on either side.
            if stripped_len + 2 > col_size:
                raise TableError("String contains words that do not fit in column.")

            result.append(f" {current_line:<{col_size - 1 + ansi_color_adds}}")

        return result

    def _ComputeColumnWidths(
        self,
        cols: list[Any],
    ) -> tuple[dict[Any, int], dict[Any, int], int, list[Any]]:
        """Compute padded largest/smallest widths, min width, and wrappable cols."""
        # Largest is the biggest data entry in a column.
        # Smallest is the same as above but with linewrap i.e. largest unbroken
        # word in the data stream.
        largest: dict[Any, int] = dict.fromkeys(cols, 0)
        smallest: dict[Any, int] = dict.fromkeys(cols, 0)

        # Find the largest and smallest values. Include Title line in equation.
        # pylint: disable=E1103
        for row in self._table:
            for key, value in row.items():
                if key not in largest:
                    continue
                if isinstance(value, list):
                    value = ", ".join(value)
                value = terminal.StripAnsiText(value)
                largest[key] = max(len(value), largest[key])
                smallest[key] = max(self._SmallestColSize(value), smallest[key])
        # pylint: enable=E1103

        min_total_width = 0
        multi_word: list[Any] = []
        # Bump up the size of each column to include minimum pad (+2).
        for key in cols:
            largest[key] += 2
            smallest[key] += 2
            min_total_width += smallest[key]
            if largest[key] != smallest[key]:
                multi_word.append(key)

        return largest, smallest, min_total_width, multi_word

    def _FormatHeaderBlock(
        self,
        cols: list[Any],
        smallest: dict[Any, int],
        color: bool,
    ) -> tuple[str, int]:
        """Format the table header and double-line rule; return (header, total_width)."""
        total_width = 0
        row_count = 0
        result_dict: dict[Any, list[str]] = {}
        for key in cols:
            result_dict[key] = self._TextJustify(key, smallest[key])
            row_count = max(row_count, len(result_dict[key]))
            total_width += smallest[key]

        header_list = _AssembleWrappedLines(cols, result_dict, smallest, row_count)
        header = "".join(header_list) + "=" * total_width
        if color and self._Header().color is not None:
            header = terminal.AnsiText(header, command_list=self._Header().color)
        return header, total_width

    def _FormatBodyRow(
        self,
        row: Row,
        cols: list[Any],
        smallest: dict[Any, int],
        color: bool,
    ) -> tuple[list[str], int]:
        """Format a single body row; return (chunks, wrapped_line_count)."""
        result_dict: dict[Any, list[str]] = {}
        row_count = 0
        for key, value in row.items():
            if key not in smallest:
                continue
            if isinstance(value, list):
                value = ", ".join(value)
            result_dict[key] = self._TextJustify(value, smallest[key])
            row_count = max(row_count, len(result_dict[key]))

        row_str = "".join(_AssembleWrappedLines(cols, result_dict, smallest, row_count))
        if color and row.color is not None:
            return [terminal.AnsiText(row_str[:-1], command_list=row.color), "\n"], row_count
        return [row_str], row_count

    def _FormatBodyBlock(
        self,
        cols: list[Any],
        smallest: dict[Any, int],
        total_width: int,
        ml_delimiter: bool,
        color: bool,
    ) -> str:
        """Format all body rows with optional multi-line delimiters."""
        body_list: list[str] = []
        # We separate multi line rows with a single line delimiter.
        prev_multi_line = False
        # Unless it is the first line in which there is already the header line.
        first_line = True
        for row in self:
            chunks, row_count = self._FormatBodyRow(row, cols, smallest, color)
            if row_count > 1:
                prev_multi_line = True
            # If current or prior line was multi-line then include delimiter.
            if not first_line and prev_multi_line and ml_delimiter:
                body_list.append("-" * total_width + "\n")
                if row_count == 1:
                    # Our current line was not wrapped, so clear flag.
                    prev_multi_line = False
            body_list.extend(chunks)
            first_line = False
        return "".join(body_list)

    def FormattedTable(
        self,
        width: int = 80,
        force_display: bool = False,
        ml_delimiter: bool = True,
        color: bool = True,
        display_header: bool = True,
        columns: Iterable[str] | None = None,
    ) -> str:
        """Returns whole table, with whitespace padding and row delimiters.

        Args:
          width: An int, the max width we want the table to fit in.
          force_display: A bool, if set to True will display table when the table
            can't be made to fit to the width.
          ml_delimiter: A bool, if set to False will not display the multi-line
            delimiter.
          color: A bool. If true, display any colours in row.colour.
          display_header: A bool. If true, display header.
          columns: A list of str, show only columns with these names.

        Returns:
          A string.  The tabled output.

        Raises:
          TableError: Width too narrow to display table.
        """
        header_values = self._Header().values
        cols = header_values if not columns else [col for col in header_values if col in columns]

        largest, smallest, min_total_width, multi_word = self._ComputeColumnWidths(cols)

        # Check if we have enough space to display the table.
        if min_total_width > width and not force_display:
            raise TableError("Width too narrow to display table.")

        # We have some columns that may need wrapping over several lines.
        if multi_word:
            _ScaleWrappedColumns(largest, smallest, multi_word, width, min_total_width)

        header, total_width = self._FormatHeaderBlock(cols, smallest, color)
        body = self._FormatBodyBlock(cols, smallest, total_width, ml_delimiter, color)

        # Add double line delimiter between header and main body.
        if display_header:
            return f"{header}\n{body}"
        return body

    def LabelValueTable(self, label_list: list[Any] | None = None) -> str:
        """Returns whole table as rows of name/value pairs.

        One (or more) column entries are used for the row prefix label.
        The remaining columns are each displayed as a row entry with the
        prefix labels appended.

        Use the first column as the label if label_list is None.

        Args:
          label_list: A list of prefix labels to use.

        Returns:
          Label/Value formatted table.

        Raises:
          TableError: If specified label is not a column header of the table.
        """
        label_list = label_list or [self._Header()[0]]
        # Ensure all labels are valid.
        for label in label_list:
            if label not in self._Header():
                raise TableError(f"Invalid label prefix: {label}.")

        sorted_list = [header for header in self._Header() if header in label_list]

        label_str = f"# LABEL {'.'.join(sorted_list)}\n"

        body = []
        for row in self:
            # Some row values are pulled into the label, stored in label_prefix.
            label_prefix = []
            value_list = []
            for key, value in row.items():
                if key in sorted_list:
                    # Set prefix.
                    label_prefix.append(value)
                else:
                    value_list.append(f"{key} {value}")

            prefix = ".".join(label_prefix)
            body.append("".join(f"{prefix}.{v}\n" for v in value_list))

        return f"{label_str}{''.join(body)}"

    table = property(_GetTable, _SetTable, doc="Whole table")
    row = property(_GetRow, _SetRow, doc="Current row")
    header = property(_Header, _SetHeader, doc="List of header entries.")
    row_index = property(_GetRowIndex, _SetRowIndex, doc="Current row.")
    size = property(_GetSize, doc="Number of rows in table.")

    def RowWith(self, column: Any, value: Any) -> Any:
        """Retrieves the first non header row with the column of the given value.

        Args:
          column: str, the name of the column to check.
          value: str, The value of the column to check.

        Returns:
          A Row() of the first row found, None otherwise.

        Raises:
          IndexError: The specified column does not exist.
        """
        return next((row for row in self._table[1:] if row[column] == value), None)

    def AddColumn(self, column: Any, default: Any = "", col_index: int = -1) -> None:
        """Appends a new column to the table.

        Args:
          column: A string, name of the column to add.
          default: Default value for entries. Defaults to ''.
          col_index: Integer index for where to insert new column.

        Raises:
          TableError: Column name already exists.
        """
        if column in self.header:
            raise TableError(f"Column {column!r} already in table.")
        if col_index == -1:
            self._table[0][column] = column
            for i in range(1, len(self._table)):
                self._table[i][column] = default
        else:
            self._table[0].Insert(column, column, col_index)
            for i in range(1, len(self._table)):
                self._table[i].Insert(column, default, col_index)
        self._header_cache = None
        self._version += 1

    def Append(self, new_values: Any) -> None:
        """Adds a new row (list) to the table.

        Args:
          new_values: Tuple, dict, or Row() of new values to append as a row.

        Raises:
          TableError: Supplied tuple not equal to table width.
        """
        if (
            self.row_class is Row
            and type(self).NewRow is TextTable.NewRow
            and type(new_values) is list
        ):
            parts = self._CachedHeaderParts()
            if parts is not None and len(new_values) == len(parts[0]):
                newrow = Row.__new__(Row)
                newrow._keys = parts[0].copy()
                newrow._index = parts[1].copy()
                newrow._values = [
                    v if type(v) is str else _ConvertNonStrCell(v) for v in new_values
                ]
                newrow.row = len(self._table)
                newrow.table = self
                newrow._color = None
                self._table.append(newrow)
                self._version += 1
                return
        newrow = self.NewRow()
        newrow.values = new_values
        self._table.append(newrow)
        self._version += 1

    def NewRow(self, value: Any = "") -> Row:
        """Fetches a new, empty row, with headers populated.

        Args:
          value: Initial value to set each row entry to.

        Returns:
          A Row() object.
        """
        newrow = self.row_class()
        newrow.row = self.size + 1
        newrow.table = self
        if self.row_class is Row and type(newrow) is Row and not newrow._keys:
            parts = self._CachedHeaderParts()
            if parts is not None:
                keys, index = parts
                newrow._keys = keys.copy()
                newrow._values = [value] * len(keys)
                newrow._index = index.copy()
                return newrow
        for header in self._Header():
            newrow[header] = value
        return newrow

    def _ReadCsvHeader(self, buf: IO[Any], separator: str) -> int | None:
        """Read and store the CSV header row; return its column count or None on EOF."""
        line = buf.readline()
        header_str = ""
        while not header_str:
            if not line:
                return None
            if not isinstance(line, str):
                line = line.decode("utf-8")
            # Remove comments.
            header_str = line.split("#")[0].strip()
            if not header_str:
                line = buf.readline()

        header_row = self.row_class()
        header_list = header_str.split(separator)
        for entry in header_list:
            entry = entry.strip()
            if entry in header_row:
                raise TableError(f"Duplicate header entry {entry!r}.")
            header_row[entry] = entry
        header_row.row = 0
        self._table[0] = header_row
        return len(header_list)

    def _BuildNumericHeader(self, header_length: int) -> None:
        """Initialise a 0..header_length-1 header row for headerless CSV data."""
        header_row = self.row_class()
        for index in range(header_length):
            header_row[index] = index
        header_row.row = 0
        self._table[0] = header_row

    def CsvToTable(self, buf: IO[Any], header: bool = True, separator: str = ",") -> int:
        """Parses buffer into tabular format.

        Strips off comments (preceded by '#').
        Optionally parses and indexes by first line (header).

        Args:
          buf: String file buffer containing CSV data.
          header: Is the first line of buffer a header.
          separator: String that CSV is separated by.

        Returns:
          int, the size of the table created.

        Raises:
          TableError: A parsing error occurred.
        """
        self.Reset()

        header_length = 0
        if header:
            parsed_len = self._ReadCsvHeader(buf, separator)
            if parsed_len is None:
                return self.size
            header_length = parsed_len

        # xreadlines would be better but not supported by StringIO for testing.
        for line in buf:
            if not isinstance(line, str):
                line = line.decode("utf-8")
            # Support commented lines, provide '#' is first character of line.
            if line.startswith("#"):
                continue

            lst = [cell.strip() for cell in line.split(separator)]
            if header and len(lst) != header_length:
                # Silently drop illegal line entries
                continue
            if not header:
                header_length = len(lst)
                self._BuildNumericHeader(header_length)
                header = True

            new_row = self.NewRow()
            new_row.values = lst
            self._table.append(new_row)
            self._version += 1

        self._header_cache = None
        self._version += 1
        return self.size

    def index(self, name: Any = None) -> int:  # pylint: disable=invalid-name
        """Returns index number of supplied column name.

        Args:
          name: string of column name.

        Raises:
          TableError: If name not found.

        Returns:
          Index of the specified header entry.
        """
        try:
            return self.header.index(name)
        except ValueError as exc:
            raise TableError(f"Unknown index name {name}.") from exc
