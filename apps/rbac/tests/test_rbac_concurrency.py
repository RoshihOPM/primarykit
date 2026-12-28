"""PostgreSQL races between role delete, role rename and role assignment."""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.contrib.auth.models import Group
from django.db import close_old_connections, connection, connections, transaction
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.rbac import serializers, views
from apps.users.models import User


def user(email, **kwargs):
    return User.objects.create_user(
        email=email, password="a-strong-password-123", email_verified=True, **kwargs
    )


def as_user(member):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(member).access_token}")
    return client


def in_thread(call):
    def run():
        close_old_connections()
        try:
            return call()
        finally:
            connections.close_all()

    return run


def wait_until_blocked_or_done(future, timeout=10):
    """Return once the request finished or its backend waits for a row lock."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if future.done():
            return
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                " AND pid <> pg_backend_pid() AND wait_event_type = 'Lock'"
            )
            if cursor.fetchone()[0]:
                return
        time.sleep(0.02)
    raise AssertionError("Request neither finished nor waited for a lock.")


def assert_no_silent_loss(delete_status, assign_status, role_id, member):
    """Exactly one command wins, and a successful assignment is still there."""
    assert sorted([delete_status, assign_status]) == [204, 400]
    assert Group.objects.filter(pk=role_id).exists() is (assign_status == 204)
    assert member.groups.filter(pk=role_id).exists() is (assign_status == 204)


@pytest.mark.django_db(transaction=True)
def test_role_assigned_after_delete_checked_usage_is_not_silently_lost(monkeypatch):
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    admin = user("admin@rbac-race.test", is_staff=True, is_superuser=True)
    member = user("member@rbac-race.test")
    role = Group.objects.create(name="race-delete-first")
    checked, release = Event(), Event()
    original = views.can_remove_role

    def paused_check(**kwargs):
        # The delete has counted assigned users and has not deleted yet.
        checked.set()
        assert release.wait(timeout=10)
        return original(**kwargs)

    monkeypatch.setattr(views, "can_remove_role", paused_check)
    client = as_user(admin)
    delete_url = reverse("rbac-roles-detail", kwargs={"pk": role.pk})
    assign_url = reverse("rbac-user-roles", kwargs={"user_id": member.pk})

    with ThreadPoolExecutor(max_workers=2) as pool:
        delete = pool.submit(in_thread(lambda: client.delete(delete_url).status_code))
        try:
            assert checked.wait(timeout=10)
            assign = pool.submit(
                in_thread(
                    lambda: (
                        client.put(assign_url, {"role_ids": [role.pk]}, format="json").status_code
                    )
                )
            )
            wait_until_blocked_or_done(assign)
        finally:
            release.set()
        assert_no_silent_loss(delete.result(timeout=15), assign.result(timeout=15), role.pk, member)


@pytest.mark.django_db(transaction=True)
def test_role_delete_waits_for_inflight_assignment_and_is_refused():
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    admin = user("admin@rbac-race.test", is_staff=True, is_superuser=True)
    member = user("member@rbac-race.test")
    role = Group.objects.create(name="race-assign-first")
    assigned, release = Event(), Event()
    client = as_user(admin)
    delete_url = reverse("rbac-roles-detail", kwargs={"pk": role.pk})
    assign_url = reverse("rbac-user-roles", kwargs={"user_id": member.pk})

    def assign_uncommitted():
        with transaction.atomic():
            response = client.put(assign_url, {"role_ids": [role.pk]}, format="json")
            assigned.set()
            assert release.wait(timeout=10)
            return response.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assign = pool.submit(in_thread(assign_uncommitted))
        try:
            assert assigned.wait(timeout=10)
            delete = pool.submit(in_thread(lambda: client.delete(delete_url).status_code))
            wait_until_blocked_or_done(delete)
        finally:
            release.set()
        assert assign.result(timeout=15) == 204
        assert delete.result(timeout=15) == 400
    assert_no_silent_loss(400, 204, role.pk, member)


@pytest.mark.django_db(transaction=True)
def test_role_patch_without_name_keeps_concurrent_rename(monkeypatch):
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    admin = user("admin@rbac-race.test", is_staff=True, is_superuser=True)
    role = Group.objects.create(name="race-old-name")
    loaded, release = Event(), Event()
    original = serializers.RoleSerializer.is_valid

    def is_valid(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        loaded.set()
        assert release.wait(timeout=10)
        return result

    monkeypatch.setattr(serializers.RoleSerializer, "is_valid", is_valid)
    client = as_user(admin)
    url = reverse("rbac-roles-detail", kwargs={"pk": role.pk})

    with ThreadPoolExecutor(max_workers=1) as pool:
        patch = pool.submit(
            in_thread(
                lambda: client.patch(url, {"permission_codes": []}, format="json").status_code
            )
        )
        try:
            assert loaded.wait(timeout=10)
            Group.objects.filter(pk=role.pk).update(name="race-new-name")
        finally:
            release.set()
        assert patch.result(timeout=15) == 200
    role.refresh_from_db()
    assert role.name == "race-new-name"


@pytest.mark.django_db(transaction=True)
def test_role_patch_does_not_recreate_concurrently_deleted_role(monkeypatch):
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    admin = user("admin@rbac-race.test", is_staff=True, is_superuser=True)
    role = Group.objects.create(name="race-deleted")
    loaded, release = Event(), Event()
    original = serializers.RoleSerializer.is_valid

    def is_valid(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        loaded.set()
        assert release.wait(timeout=10)
        return result

    monkeypatch.setattr(serializers.RoleSerializer, "is_valid", is_valid)
    client = as_user(admin)
    url = reverse("rbac-roles-detail", kwargs={"pk": role.pk})

    with ThreadPoolExecutor(max_workers=1) as pool:
        patch = pool.submit(
            in_thread(
                lambda: client.patch(url, {"permission_codes": []}, format="json").status_code
            )
        )
        try:
            assert loaded.wait(timeout=10)
            Group.objects.filter(pk=role.pk).delete()
        finally:
            release.set()
        assert patch.result(timeout=15) == 404
    assert not Group.objects.filter(pk=role.pk).exists()
