"""PostgreSQL races in the organization/branch PATCH and branch POST views."""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.db import close_old_connections, connection, connections, transaction
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.organizations.models import Branch, Membership, Organization
from apps.organizations.services import update_membership
from apps.users.models import User


def account(email):
    user = User.objects.create_user(
        email=email, password="A-long-password-8123", email_verified=True
    )
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
    return user, api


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


def race(uncommitted_change, request):
    """Run request while uncommitted_change holds its locks, then commit the change."""
    changed, release = Event(), Event()

    def change():
        close_old_connections()
        try:
            with transaction.atomic():
                uncommitted_change()
                changed.set()
                assert release.wait(timeout=10)
        finally:
            connections.close_all()

    def attempt():
        close_old_connections()
        try:
            return request().status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(change)
        try:
            assert changed.wait(timeout=10)
            second = pool.submit(attempt)
            wait_until_blocked_or_done(second)
        finally:
            release.set()
        first.result(timeout=15)
        return second.result(timeout=15)


@pytest.mark.django_db(transaction=True)
def test_branch_patch_cannot_reactivate_concurrently_deactivated_branch():
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    owner, api = account("branch-stale@view-race.test")
    org = Organization.objects.create(slug="view-branch-stale", name="Stale")
    Membership.objects.create(organization=org, user=owner, role=Membership.Role.OWNER)
    branch = Branch.objects.create(organization=org, code="main", name="Main")
    url = reverse("org-branch-detail", kwargs={"org_id": org.pk, "branch_id": branch.pk})

    status_code = race(
        lambda: Branch.objects.filter(pk=branch.pk).update(is_active=False),
        lambda: api.patch(url, {"name": "Renamed"}, format="json"),
    )

    branch.refresh_from_db()
    assert branch.is_active is False
    assert branch.name == "Main"
    assert status_code == 404


@pytest.mark.django_db(transaction=True)
def test_organization_patch_cannot_reactivate_concurrently_deactivated_organization():
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    owner, api = account("org-stale@view-race.test")
    org = Organization.objects.create(slug="view-org-stale", name="Stale")
    Membership.objects.create(organization=org, user=owner, role=Membership.Role.OWNER)

    status_code = race(
        lambda: Organization.objects.filter(pk=org.pk).update(is_active=False),
        lambda: api.patch(
            reverse("org-detail", kwargs={"pk": org.pk}), {"name": "Renamed"}, format="json"
        ),
    )

    org.refresh_from_db()
    assert org.is_active is False
    assert org.name == "Stale"
    assert status_code == 404


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("command", ["organization-patch", "branch-patch", "branch-post"])
def test_admin_demoted_in_flight_cannot_commit_admin_command(command):
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    owner, _ = account("owner@view-race.test")
    admin, api = account("admin@view-race.test")
    org = Organization.objects.create(slug="view-demotion", name="Before")
    Membership.objects.create(organization=org, user=owner, role=Membership.Role.OWNER)
    member = Membership.objects.create(organization=org, user=admin, role=Membership.Role.ADMIN)
    branch = Branch.objects.create(organization=org, code="main", name="Before")
    branches = reverse("org-branches", kwargs={"org_id": org.pk})
    requests = {
        "organization-patch": lambda: api.patch(
            reverse("org-detail", kwargs={"pk": org.pk}), {"name": "After"}, format="json"
        ),
        "branch-patch": lambda: api.patch(
            reverse("org-branch-detail", kwargs={"org_id": org.pk, "branch_id": branch.pk}),
            {"name": "After"},
            format="json",
        ),
        "branch-post": lambda: api.post(branches, {"code": "new", "name": "After"}, format="json"),
    }

    status_code = race(
        lambda: update_membership(
            actor=owner,
            organization=org,
            membership_id=member.pk,
            new_role=Membership.Role.MEMBER,
        ),
        requests[command],
    )

    assert status_code == 403
    org.refresh_from_db()
    branch.refresh_from_db()
    assert (org.name, branch.name) == ("Before", "Before")
    assert Branch.objects.filter(organization=org).count() == 1
