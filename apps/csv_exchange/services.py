"""Bounded CSV parsing and Excel-injection-safe serialization.

No ORM writes, external storage, transport, implicit tenant selection or role checks.
The caller must authorize the dataset and commit validated rows transactionally.
"""

import csv
import io
import re
from collections.abc import Callable, Iterable, Iterator, Mapping

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import ValidationError as DRFValidationError

_MAX_BYTES = 2 * 1024 * 1024
_MAX_ROWS = 1000
_MAX_CELL_CHARS = 32768
# ASCII and fullwidth formula triggers; Unicode whitespace, control characters, BOM
# and zero-width characters that a spreadsheet may skip in front of them.
_FORMULA = "=+\\-@\uff1d\uff0b\uff0d\uff20"
_SKIPPED = "\\s\x00-\x1f\x7f\ufeff\u200b-\u200d\u2060"
_LEADING_FORMULA = re.compile(f"[{_SKIPPED}]*[{_FORMULA}]")
# A ';'-locale spreadsheet, or a paste, starts a new cell after ';', tab or a line
# break. Each run of separators and skipped characters is matched exactly once and
# the character after it is captured; a lookahead from every separator would rescan
# the rest of the run and make one cell of N line breaks quadratic.
_SEPARATOR_RUN = re.compile(f"[;{_SKIPPED}]+(?=(.?))", re.DOTALL)
_IS_FORMULA = re.compile(f"[{_FORMULA}]")
_SEPARATOR = re.compile("([;\t\r\n])")
# Row validators legitimately signal bad cells with these (Decimal, int, dict/list
# lookups, Django/DRF validators). Anything else is a programming error.
_ROW_ERRORS = (
    ValueError,
    TypeError,
    ArithmeticError,
    LookupError,
    DjangoValidationError,
    DRFValidationError,
)


class CsvValidationError(ValueError):
    """Bad input with a safe, non-PII diagnostic."""


def _columns(columns: tuple[str, ...]) -> None:
    if (
        not isinstance(columns, tuple)
        or not columns
        or len(columns) > 64
        or any(not isinstance(x, str) or not x or len(x) > 128 for x in columns)
        or len(set(columns)) != len(columns)
    ):
        raise CsvValidationError("Provide 1-64 unique named columns")


def _neutralize_embedded(text: str) -> tuple[str, int]:
    """Put an apostrophe after every separator that only skipped characters
    separate from a formula trigger; return the text and the number inserted."""
    count = 0

    def mark(match: re.Match[str]) -> str:
        nonlocal count
        run = match[0]
        if not _IS_FORMULA.match(match[1]):
            return run
        # Only skipped characters may sit between a separator and the trigger, so
        # nothing before the last ';' of the run qualifies.
        start = max(run.rfind(";"), 0)
        marked, inserted = _SEPARATOR.subn(r"\1'", run[start:])
        count += inserted
        return run[:start] + marked

    return _SEPARATOR_RUN.sub(mark, text), count


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    # Excel can treat leading spaces and control characters as formula prefixes.
    # Force text for untrusted cells; client must accept that negative numbers
    # will also be serialized as explicit text.
    # A formula after an embedded ';', tab or line break is neutralized in place:
    # quoting alone does not stop a ';'-locale import from splitting the cell.
    safe, embedded = _neutralize_embedded(text)
    if _LEADING_FORMULA.match(text) or text.startswith(("\t", "\r", "\n")):
        safe = "'" + safe
    # Same minimal quoting as csv.writer, plus forced quotes around neutralized cells.
    if embedded or any(c in safe for c in ',"\r\n'):
        return '"' + safe.replace('"', '""') + '"'
    return safe


def _line(values: Iterable[object]) -> str:
    # A lone empty field is quoted so the row is not read back as a blank line.
    return (",".join(_cell(value) for value in values) or '""') + "\r\n"


def export_csv(
    rows: Iterable[Mapping[str, object]],
    *,
    columns: tuple[str, ...],
    max_rows: int = _MAX_ROWS,
) -> Iterator[str]:
    """Yield one CSV row at a time with a closed, explicit field allowlist."""
    _columns(columns)
    if not isinstance(max_rows, int) or isinstance(max_rows, bool) or not 1 <= max_rows <= 100000:
        raise ValueError("max_rows must be between 1 and 100000")
    yield _line(columns)
    for i, row in enumerate(rows):
        if i >= max_rows:
            raise CsvValidationError("Export row limit exceeded")
        if not isinstance(row, Mapping) or any(c not in row for c in columns):
            raise CsvValidationError("Row is missing an allowed column")
        yield _line(row[c] for c in columns)


def validate_csv[T](
    content: bytes,
    *,
    columns: tuple[str, ...],
    validate_row: Callable[[dict[str, str]], T] | None = None,
    max_bytes: int = _MAX_BYTES,
    max_rows: int = _MAX_ROWS,
) -> list[T] | list[dict[str, str]]:
    """Validate a bounded UTF-8 CSV in memory; NEVER persist rows automatically."""
    _columns(columns)
    if (
        not isinstance(max_bytes, int)
        or isinstance(max_bytes, bool)
        or not 1 <= max_bytes <= _MAX_BYTES
    ):
        raise ValueError("Invalid max_bytes")
    if (
        not isinstance(max_rows, int)
        or isinstance(max_rows, bool)
        or not 1 <= max_rows <= _MAX_ROWS
    ):
        raise ValueError("Invalid max_rows")
    if not isinstance(content, bytes) or len(content) > max_bytes:
        raise CsvValidationError("CSV must be bytes within the upload size limit")
    try:
        decoded = content.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise CsvValidationError("CSV must be UTF-8") from exc
    if "\x00" in decoded:
        raise CsvValidationError("NUL characters are forbidden")

    reader = csv.reader(io.StringIO(decoded, newline=""), strict=True)
    try:
        header = next(reader)
    except (StopIteration, csv.Error) as exc:
        raise CsvValidationError("CSV must have a valid header") from exc
    if (
        len(header) != len(columns)
        or len(set(header)) != len(header)
        or set(header) != set(columns)
    ):
        raise CsvValidationError("CSV header does not match the allowed columns")

    results = []
    try:
        for index, fields in enumerate(reader, start=1):
            if index > max_rows:
                raise CsvValidationError("CSV import row limit exceeded")
            if len(fields) != len(header):
                raise CsvValidationError(f"CSV row {index} has an invalid field count")
            if any(len(cell) > _MAX_CELL_CHARS for cell in fields):
                raise CsvValidationError(f"CSV row {index} exceeds the cell size limit")
            row = dict(zip(header, fields, strict=True))
            try:
                results.append(validate_row(row) if validate_row else row)
                rejected = False
            except _ROW_ERRORS:
                rejected = True
            if rejected:
                # Validation callbacks must not disclose the actual cell content. Raised
                # outside the handler so the callback's exception, whose message usually
                # quotes the cell, is neither __cause__ nor __context__ of this error.
                raise CsvValidationError(f"CSV row {index} failed validation")
    except csv.Error as exc:
        raise CsvValidationError("Malformed CSV quoting") from exc
    return results
