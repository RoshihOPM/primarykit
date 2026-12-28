"""PostgreSQL races: a profile PATCH must not undo a deactivation or password change."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.db import close_old_connections, connection, connections
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.users import serializers
from apps.users.models import User

OLD_PASSWORD = "A-strong-test-password-329"
NEW_PASSWORD = "Another-strong-password-774"


def new_user(email, **kwargs):
    return User.objects.create_user(
        email=email, password=OLD_PASSWORD, email_verified=True, **kwargs
    )


def api(user):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
    return client


def patch_paused_after_load(monkeypatch, serializer_class, client, url, body):
    """Start a PATCH and stop it after the view loaded and validated the user."""
    loaded, release = Event(), Event()
    original = serializer_class.is_valid

    def is_valid(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        loaded.set()
        assert release.wait(timeout=10)
        return result

    monkeypatch.setattr(serializer_class, "is_valid", is_valid)

    def request():
        close_old_connections()
        try:
            return client.patch(url, body, format="json").status_code
        finally:
            connections.close_all()

    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(request)
    assert loaded.wait(timeout=10)
    return pool, future, release


def commit_competing_security_changes(user_id, **flags):
    """Another committed writer: deactivation, new password, changed privilege flags."""
    changed = User.objects.get(pk=user_id)
    changed.set_password(NEW_PASSWORD)
    changed.is_active = False
    for name, value in flags.items():
        setattr(changed, name, value)
    changed.save(update_fields=["password", "is_active", *flags])


def assert_security_state_kept(user_id, **flags):
    user = User.objects.get(pk=user_id)
    assert user.first_name == "Renamed"
    assert user.is_active is False
    assert user.check_password(NEW_PASSWORD)
    assert not user.check_password(OLD_PASSWORD)
    for name, value in flags.items():
        assert getattr(user, name) is value


@pytest.mark.django_db(transaction=True)
def test_own_profile_patch_keeps_concurrent_deactivation_and_password(monkeypatch):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row locking required")
    member = new_user("stale-me@example.com", is_superuser=True)
    pool, future, release = patch_paused_after_load(
        monkeypatch,
        serializers.UserProfileUpdateSerializer,
        api(member),
        reverse("users-me"),
        {"first_name": "Renamed"},
    )
    try:
        commit_competing_security_changes(member.pk, is_superuser=False, email_verified=False)
    finally:
        release.set()
    with pool:
        assert future.result(timeout=15) == 200
    assert_security_state_kept(member.pk, is_superuser=False, email_verified=False)


@pytest.mark.django_db(transaction=True)
def test_admin_profile_patch_keeps_concurrent_deactivation_and_password(monkeypatch):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row locking required")
    admin = new_user("stale-admin@example.com", is_staff=True, is_superuser=True)
    member = new_user("stale-target@example.com", is_superuser=True)
    pool, future, release = patch_paused_after_load(
        monkeypatch,
        serializers.AdminUserUpdateSerializer,
        api(admin),
        reverse("admin-users-detail", kwargs={"pk": member.pk}),
        {"first_name": "Renamed"},
    )
    try:
        commit_competing_security_changes(member.pk, is_superuser=False, email_verified=False)
    finally:
        release.set()
    with pool:
        assert future.result(timeout=15) == 200
    assert_security_state_kept(member.pk, is_superuser=False, email_verified=False)
