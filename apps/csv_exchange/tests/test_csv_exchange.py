import csv
import decimal
import io
import random
import re
import time
import traceback

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import ValidationError as DRFValidationError

from apps.csv_exchange import services
from apps.csv_exchange.services import CsvValidationError, export_csv, validate_csv


def test_export_escapes_formula_cells_in_headers_and_values():
    rows = [{"name": '=HYPERLINK("x")', "amount": -12}, {"name": "safe", "amount": "+12"}]
    data = "".join(export_csv(rows, columns=("name", "amount")))
    assert "'=HYPERLINK" in data
    assert "'-12" in data
    assert "'+12" in data
    assert validate_csv(data.encode(), columns=("name", "amount"))[0]["name"].startswith("'=")


def test_csv_bom_reordered_header_and_caller_validator():
    rows = validate_csv(
        b"\xef\xbb\xbfage,name\r\n17,alice\r\n",
        columns=("name", "age"),
        validate_row=lambda row: {"name": row["name"], "age": int(row["age"])},
    )
    assert rows == [{"name": "alice", "age": 17}]


@pytest.mark.parametrize(
    "content",
    [
        b"name,name\nfirst,second\n",
        b"name,extra\na,b\n",
        b"name\n\xff\n",
        b"name\nhello\x00world\n",
        b'name\n"unterminated\n',
        b"name\na,b\n",
    ],
)
def test_invalid_input_is_rejected(content):
    with pytest.raises(CsvValidationError):
        validate_csv(content, columns=("name",))


def test_import_limits_and_transaction_free_validation():
    with pytest.raises(CsvValidationError, match="row limit"):
        validate_csv(b"name\na\nb\n", columns=("name",), max_rows=1)
    with pytest.raises(CsvValidationError, match="size limit"):
        validate_csv(b"name\n" + b"x" * 20, columns=("name",), max_bytes=10)
    with pytest.raises(CsvValidationError, match="failed validation"):
        validate_csv(
            b"name\nwrong\n",
            columns=("name",),
            validate_row=lambda _row: int("not-int"),
        )
    with pytest.raises(CsvValidationError, match="cell size"):
        validate_csv(b"name\n" + b"x" * 32769, columns=("name",))


def test_export_never_serializes_fields_outside_allowlist():
    result = "".join(export_csv([{"name": "public", "password": "private"}], columns=("name",)))
    assert "password" not in result and "private" not in result


def test_export_row_budget_stops_stream():
    with pytest.raises(CsvValidationError, match="row limit"):
        list(export_csv([{"name": "one"}, {"name": "two"}], columns=("name",), max_rows=1))


def _export_one(value):
    data = "".join(export_csv([{"name": value}], columns=("name",)))
    return data.split("\r\n", 1)[1]


@pytest.mark.parametrize(
    "value",
    [
        "\u00a0=1+1",
        "\x0b=1+1",
        "\ufeff=1+1",
        "\u200b@SUM(A1)",
        "\uff1d1+1",
        " \uff0b1",
        "\uff0d1",
        "\uff20SUM(A1)",
    ],
)
def test_export_escapes_formulas_hidden_behind_unicode_prefixes(value):
    assert _export_one(value) == "'" + value + "\r\n"


@pytest.mark.parametrize("separator", [";", "\t", "\n", "\r"])
@pytest.mark.parametrize("formula", ["=", "+", "-", "@", "\uff1d"])
def test_export_neutralizes_formulas_after_embedded_separators(separator, formula):
    value = f"a{separator}{formula}HYPERLINK(1){separator} {formula}2{separator}b"
    line = _export_one(value)
    safe = f"a{separator}'{formula}HYPERLINK(1){separator}' {formula}2{separator}b"
    # Quoted as one cell, and still harmless if a ';'-locale spreadsheet splits it.
    assert line == f'"{safe}"\r\n'
    for part in line.strip('"\r\n').replace("\t", ";").replace("\n", ";").split(";"):
        assert not part.lstrip().startswith(("=", "+", "-", "@", "\uff1d"))
    parsed = validate_csv(("name\r\n" + line).encode(), columns=("name",))
    assert parsed == [{"name": safe}]


def test_export_escapes_both_leading_and_embedded_formulas():
    assert _export_one("=1;=2") == "\"'=1;'=2\"\r\n"


@pytest.mark.parametrize(
    "row",
    [
        {"name": "plain", "amount": 12},
        {"name": "a;b", "amount": "1;2"},
        {"name": "tab\there", "amount": "x = y"},
        {"name": "a-b@example.test", "amount": "1+1=2"},
        {"name": 'quote "q", comma', "amount": "multi\nline"},
        {"name": "", "amount": None},
        {"name": " padded ", "amount": 1.5},
        {"name": "\u00a0nbsp", "amount": "\uff21"},
    ],
)
def test_export_keeps_ordinary_values_byte_identical_to_csv_writer(row):
    columns = ("name", "amount")
    expected = io.StringIO(newline="")
    writer = csv.writer(expected, lineterminator="\r\n")
    writer.writerow(columns)
    writer.writerow("" if row[c] is None else str(row[c]) for c in columns)
    assert "".join(export_csv([row], columns=columns)) == expected.getvalue()


def test_export_single_empty_column_stays_a_readable_row():
    data = "".join(export_csv([{"name": ""}, {"name": None}], columns=("name",)))
    assert data == 'name\r\n""\r\n""\r\n'
    assert validate_csv(data.encode(), columns=("name",)) == [{"name": ""}, {"name": ""}]


def _raise(exc):
    raise exc


@pytest.mark.parametrize(
    "make_error",
    [
        lambda cell: decimal.Decimal(cell),
        lambda cell: 1 / int(cell[:0] or 0),
        lambda cell: {}[cell],
        lambda cell: [][len(cell)],
        lambda cell: _raise(DjangoValidationError(f"bad {cell}")),
        lambda cell: _raise(DRFValidationError({"name": f"bad {cell}"})),
        lambda cell: _raise(ValueError(f"bad {cell}")),
        lambda cell: _raise(TypeError(f"bad {cell}")),
    ],
)
def test_row_validator_errors_are_wrapped_without_chaining_cell_values(make_error):
    secret = "private-cell-4111111111111111"
    with pytest.raises(CsvValidationError, match="CSV row 1 failed validation") as error:
        validate_csv(
            f"name\n{secret}\n".encode(),
            columns=("name",),
            validate_row=lambda row: make_error(row["name"]),
        )
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    rendered = "".join(traceback.format_exception(error.value))
    assert secret not in rendered


def test_row_validator_programming_errors_are_not_masked():
    with pytest.raises(AttributeError):
        validate_csv(b"name\nx\n", columns=("name",), validate_row=lambda row: row.missing)


# Copy of the lookahead implementation the run-based one replaced: quadratic on a
# long whitespace run, kept here only as the reference for output equivalence.
_OLD_EMBEDDED_FORMULA = re.compile(f"([;\t\r\n])(?=[{services._SKIPPED}]*[{services._FORMULA}])")


def test_embedded_formula_neutralization_matches_the_reference_regex():
    alphabet = (
        ";;\t\r\n  \x00\x0b\x1f\x7f\ufeff\u200b\u2060\u00a0=+-@\uff1d\uff0b\uff0d\uff20a1,\"'"
    )
    rng = random.Random(20261228)
    cases = ["", ";", "=", ";=", ";;\n=", "a  =1", "\n\n\n-", "a;\n \t+", ";\n;x\n=", "\r\n@"]
    cases += ["".join(rng.choices(alphabet, k=rng.randint(0, 24))) for _ in range(40000)]
    for text in cases:
        assert services._neutralize_embedded(text) == _OLD_EMBEDDED_FORMULA.subn(r"\1'", text), (
            repr(text)
        )


@pytest.mark.parametrize("tail", ["", "=1", "x"])
@pytest.mark.parametrize("unit", ["\n", "\t", " ;", "\r\n"])
def test_export_of_a_huge_separator_run_is_linear(unit, tail):
    cell = "a" + unit * 200_000 + tail
    started = time.perf_counter()
    line = "".join(export_csv([{"a": cell}], columns=("a",), max_rows=1))
    assert time.perf_counter() - started < 2
    assert len(line) >= len(cell)
    assert ("'=1" in line) is (tail == "=1")
