"""PostgreSQL: administrators acting on each other must not deadlock on the audit FK.

Each command locks a User (or Group) row and then inserts an audit row whose actor
foreign key needs FOR KEY SHARE on the actor's own user row. With plain FOR UPDATE
locks, the two transactions wait for each other and one gets HTTP 500.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, BrokenBarrierError, Event

import pytest
from django.contrib.auth.models import Group
from django.db import connection
from django.urls import reverse

from apps.audit.models import AuditEvent
from apps.rbac import views

from .test_rbac_concurrency import as_user, in_thread, user, wait_until_blocked_or_done


def superuser(email):
    return user(email, is_staff=True, is_superuser=True)


@pytest.mark.django_db(transaction=True)
def test_two_admins_assigning_roles_to_each_other_do_not_deadlock(monkeypatch):
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    first, second = superuser("first@rbac-deadlock.test"), superuser("second@rbac-deadlock.test")
    role_a, role_b = (
        Group.objects.create(name="deadlock-a"),
        Group.objects.create(name="deadlock-b"),
    )
    both_locked = Barrier(2)
    original = views.record_audit_event

    def audit_after_both_hold_their_locks(**kwargs):
        # Each request has locked the *other* admin's user row at this point.
        try:
            both_locked.wait(timeout=10)
        except BrokenBarrierError:
            pass
        return original(**kwargs)

    monkeypatch.setattr(views, "record_audit_event", audit_after_both_hold_their_locks)

    def assign(actor, target, role):
        url = reverse("rbac-user-roles", kwargs={"user_id": target.pk})
        client = as_user(actor)
        return in_thread(
            lambda: client.put(url, {"role_ids": [role.pk]}, format="json").status_code
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(assign(first, second, role_a))
        two = pool.submit(assign(second, first, role_b))
        assert (one.result(timeout=30), two.result(timeout=30)) == (204, 204)

    assert not both_locked.broken
    assert list(second.groups.all()) == [role_a]
    assert list(first.groups.all()) == [role_b]
    assert AuditEvent.objects.filter(action="rbac.user.roles.changed").count() == 2


@pytest.mark.django_db(transaction=True)
def test_role_edit_and_assignment_of_that_role_to_the_editor_do_not_deadlock(monkeypatch, settings):
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    settings.RBAC_ASSIGNABLE_PERMISSIONS = ["auth.view_group"]
    editor, assigner = (
        superuser("editor@rbac-deadlock.test"),
        superuser("assigner@rbac-deadlock.test"),
    )
    role = Group.objects.create(name="deadlock-shared")
    role_locked, release = Event(), Event()
    original = views.record_audit_event

    def paused_audit(**kwargs):
        if kwargs["action"] == "rbac.role.updated":
            # The editor holds the role lock and has not referenced its user row yet.
            role_locked.set()
            assert release.wait(timeout=10)
        return original(**kwargs)

    monkeypatch.setattr(views, "record_audit_event", paused_audit)
    edit_url = reverse("rbac-roles-detail", kwargs={"pk": role.pk})
    assign_url = reverse("rbac-user-roles", kwargs={"user_id": editor.pk})
    editing, assigning = as_user(editor), as_user(assigner)

    with ThreadPoolExecutor(max_workers=2) as pool:
        edit = pool.submit(
            in_thread(
                lambda: (
                    editing.patch(
                        edit_url, {"permission_codes": ["auth.view_group"]}, format="json"
                    ).status_code
                )
            )
        )
        try:
            assert role_locked.wait(timeout=10)
            # Locks the editor's user row, then waits for the role lock.
            assign = pool.submit(
                in_thread(
                    lambda: (
                        assigning.put(
                            assign_url, {"role_ids": [role.pk]}, format="json"
                        ).status_code
                    )
                )
            )
            wait_until_blocked_or_done(assign)
            assert not assign.done()
        finally:
            release.set()
        assert (edit.result(timeout=30), assign.result(timeout=30)) == (200, 204)

    assert list(editor.groups.all()) == [role]
    assert list(role.permissions.values_list("codename", flat=True)) == ["view_group"]
