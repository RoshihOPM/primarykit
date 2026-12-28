import pytest
from django.db import NotSupportedError, connection
from django.test.utils import CaptureQueriesContext

from apps.search.services import search_queryset
from apps.users.models import User


def _search(queryset, **options):
    return search_queryset(
        queryset,
        scope_filters={"email": "owner@example.test"},
        text="needle",
        fields=("first_name",),
        **options,
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"scope_filters": {}},
        {"scope_filters": {"email": None}},
        {"scope_filters": {"email__isnull": True}},
        {"text": "nee\x00dle"},
        {"text": ""},
        {"text": "x" * 201},
        {"fields": ("password", "email__contains")},
        {"fields": ("last_login",)},
        {"fields": ("first_name", "first_name")},
        {"limit": 0},
        {"limit": 101},
    ],
)
def test_invalid_input_rejected_before_database(kwargs):
    values = {
        "scope_filters": {"email": "owner@example.test"},
        "text": "needle",
        "fields": ("first_name",),
        "limit": 25,
    }
    values.update(kwargs)
    with pytest.raises(ValueError):
        search_queryset(User.objects.all(), **values)


def test_no_sqlite_fallback():
    if connection.vendor == "postgresql":
        pytest.skip("PostgreSQL integration tested below")
    with pytest.raises(NotSupportedError):
        _search(User.objects.all())


@pytest.mark.django_db
def test_search_respects_authorized_querysets_and_owner_scope():
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL-only integration")
    owner = User.objects.create_user(
        email="owner@example.test", password="test-password", first_name="needle"
    )
    other = User.objects.create_user(
        email="other@example.test", password="test-password", first_name="needle"
    )
    authorized = User.objects.filter(pk__in=[owner.pk, other.pk])
    found = list(_search(authorized))
    assert [user.pk for user in found] == [owner.pk]
    found = list(_search(User.objects.filter(pk=other.pk)))
    assert found == []


_ROWS = ("red bicycle", "red car", "blue boat", "needle")


def _search_rows(text):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL-only integration")
    for index, name in enumerate(_ROWS):
        User.objects.create_user(
            email=f"fts-{index}@example.test",
            password="test-password",
            first_name=name,
            last_name="fts-scope",
        )
    found = search_queryset(
        User.objects.all(),
        scope_filters={"last_name": "fts-scope"},
        text=text,
        fields=("first_name",),
    )
    return [user.first_name for user in found]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("red bicycle", ["red bicycle"]),
        ("bicycle red", ["red bicycle"]),
        ('"red bicycle"', ["red bicycle"]),
        ('"bicycle red"', []),
        ("red", ["red bicycle", "red car"]),
        ("red -car", ["red bicycle"]),
        ("-red", ["blue boat", "needle"]),
        ("red or blue", ["red bicycle", "red car", "blue boat"]),
        ("absent", []),
        ("red absent", []),
        ("!!!", []),
    ],
)
def test_only_real_full_text_matches_are_returned(text, expected):
    assert sorted(_search_rows(text)) == sorted(expected)


@pytest.mark.django_db
def test_search_vector_is_not_selected_for_every_row():
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL-only integration")
    User.objects.create_user(
        email="owner@example.test", password="test-password", first_name="needle"
    )
    with CaptureQueriesContext(connection) as queries:
        found = list(_search(User.objects.all()))
    assert len(found) == 1
    assert not hasattr(found[0], "_primarykit_vector")
    assert len(queries) == 1
    sql = queries[0]["sql"]
    select_list, rest = sql.split(" FROM ", 1)
    # The vector filters (WHERE ... @@) and feeds ts_rank; it is never a column.
    assert "_primarykit_vector" not in sql
    assert select_list.count("to_tsvector") == select_list.count("ts_rank(to_tsvector") == 1
    assert "@@" in rest and "ORDER BY" in rest
