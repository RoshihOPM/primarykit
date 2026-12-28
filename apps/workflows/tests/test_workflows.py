"""Rules, authorization, optimistic locking and history integration."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from threading import Barrier, BrokenBarrierError

import pytest
from django.db import close_old_connections, connection, connections, models, router, transaction
from django.test.utils import isolate_apps

from apps.workflows.domain import (
    GuardRejected,
    InvalidTransition,
    StaleTransition,
    TransitionRule,
    WorkflowDefinition,
    WorkflowPermissionDenied,
    decide,
)
from apps.workflows.models import WorkflowStateMixin, WorkflowTransitionHistory
from apps.workflows.services import _parent_links, advance


@pytest.fixture
def definition():
    return WorkflowDefinition(
        states=frozenset({"draft", "approved", "rejected"}),
        initial="draft",
        terminal=frozenset({"approved", "rejected"}),
        transitions=(
            TransitionRule(
                "draft",
                "approve",
                "approved",
                guard=lambda ctx: ctx.aggregate.approvable,
                permission=lambda ctx: ctx.actor == "manager",
            ),
            TransitionRule("draft", "reject", "rejected"),
        ),
    )


def decide_for(definition, **overrides):
    from types import SimpleNamespace

    values = {
        "scope": "order:tenant1",
        "aggregate_id": "82",
        "state": "draft",
        "version": 0,
        "action": "approve",
        "actor": "manager",
        "aggregate": SimpleNamespace(approvable=True),
    }
    values.update(overrides)
    return decide(definition, **values)


def test_deterministic_event_and_immutable_definition(definition):
    a = decide_for(definition)
    b = decide_for(definition, metadata={"reason": "internal"})
    assert a == b
    assert a.version == 1
    assert a.from_state == "draft"
    assert a.to_state == "approved"
    with pytest.raises(FrozenInstanceError):
        a.version = 99
    assert decide_for(definition, version=1).event_id != a.event_id
    assert decide_for(definition, aggregate_id="83").event_id != a.event_id
    assert decide_for(definition, scope="order:tenant2").event_id != a.event_id


@pytest.mark.parametrize(
    "state,action",
    [
        ("approved", "reject"),
        ("rejected", "approve"),
        ("draft", "unknown"),
        ("missing", "approve"),
    ],
)
def test_invalid_transitions_fail_closed(definition, state, action):
    with pytest.raises(InvalidTransition):
        decide_for(definition, state=state, action=action)


def test_permissions_and_guards_are_separate(definition):
    with pytest.raises(WorkflowPermissionDenied):
        decide_for(definition, actor="worker")
    from types import SimpleNamespace

    with pytest.raises(GuardRejected):
        decide_for(definition, aggregate=SimpleNamespace(approvable=False))
    assert decide_for(definition, action="reject", actor="worker").to_state == "rejected"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"states": frozenset()},
        {"states": frozenset({"draft", "Invalid"})},
        {"initial": "unknown"},
        {"terminal": frozenset({"unknown"})},
        {"transitions": (TransitionRule("approved", "undo", "draft"),)},
        {"transitions": (TransitionRule("draft", "noop", "draft"),)},
        {"transitions": (TransitionRule("missing", "approve", "approved"),)},
        {
            "transitions": (
                TransitionRule("draft", "approve", "approved"),
                TransitionRule("draft", "approve", "rejected"),
            )
        },
    ],
)
def test_invalid_workflow_definitions(kwargs):
    values = {
        "states": frozenset({"draft", "approved"}),
        "initial": "draft",
        "terminal": frozenset({"approved"}),
        "transitions": (TransitionRule("draft", "approve", "approved"),),
    }
    values.update(kwargs)
    with pytest.raises(ValueError):
        WorkflowDefinition(**values)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"scope": ""},
        {"scope": "tenant/injected"},
        {"aggregate_id": "../etc"},
        {"aggregate_id": ""},
        {"version": -1},
        {"version": True},
        {"version": 2**31 - 1},
    ],
)
def test_invalid_identity_and_version_are_rejected(definition, kwargs):
    with pytest.raises(ValueError):
        decide_for(definition, **kwargs)


def test_policy_returns_must_explicitly_allow():
    definition = WorkflowDefinition(
        states=frozenset({"one", "two"}),
        initial="one",
        terminal=frozenset({"two"}),
        transitions=(TransitionRule("one", "go", "two", permission=lambda ctx: 1),),
    )
    with pytest.raises(WorkflowPermissionDenied):
        decide_for(definition, state="one", action="go", aggregate_id="x", actor="manager")


@pytest.fixture
def aggregate_model():
    with isolate_apps("apps.workflows"):

        class TestAggregate(WorkflowStateMixin):
            owner_key = models.CharField(max_length=64)
            approvable = models.BooleanField(default=True)

            class Meta:
                app_label = "workflows"

        with connection.schema_editor() as editor:
            editor.create_model(TestAggregate)
        try:
            yield TestAggregate
        finally:
            with connection.schema_editor() as editor:
                editor.delete_model(TestAggregate)


def _advance(definition, model, pk, **kwargs):
    args = {
        "definition": definition,
        "queryset": model.objects.all(),
        "pk": pk,
        "expected_version": 0,
        "action": "approve",
        "scope": "orders:tenant1",
        "actor": "manager",
        "authorize": lambda actor, obj: actor == "manager" and obj.owner_key == "tenant1",
    }
    args.update(kwargs)
    return advance(**args)


@pytest.mark.django_db(transaction=True)
def test_atomic_transition_persists_state_and_history(aggregate_model, definition):
    obj = aggregate_model.objects.create(owner_key="tenant1", workflow_state="draft")
    event = _advance(definition, aggregate_model, obj.pk, record_history=True)
    obj.refresh_from_db()
    assert (obj.workflow_state, obj.workflow_version) == ("approved", 1)
    rows = list(WorkflowTransitionHistory.objects.all())
    assert len(rows) == 1
    assert rows[0].event_id == event.event_id
    assert (rows[0].scope, rows[0].aggregate_id, rows[0].version) == (
        "orders:tenant1",
        str(obj.pk),
        1,
    )


@pytest.mark.django_db(transaction=True)
def test_repeated_and_wrong_version_rejected(aggregate_model, definition):
    obj = aggregate_model.objects.create(owner_key="tenant1", workflow_state="draft")
    _advance(definition, aggregate_model, obj.pk, record_history=True)
    with pytest.raises(StaleTransition):
        _advance(definition, aggregate_model, obj.pk, record_history=True)
    with pytest.raises(StaleTransition):
        _advance(definition, aggregate_model, obj.pk, expected_version=5, action="reject")
    assert WorkflowTransitionHistory.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_authorization_denies_cross_owner_and_superuser(aggregate_model, definition):
    foreign = aggregate_model.objects.create(owner_key="tenant2", workflow_state="draft")
    for actor in ("manager", "superuser"):
        with pytest.raises(WorkflowPermissionDenied):
            _advance(definition, aggregate_model, foreign.pk, actor=actor, record_history=True)
    foreign.refresh_from_db()
    assert foreign.workflow_version == 0
    assert not WorkflowTransitionHistory.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_guard_failure_does_not_write(aggregate_model, definition):
    obj = aggregate_model.objects.create(
        owner_key="tenant1", workflow_state="draft", approvable=False
    )
    with pytest.raises(GuardRejected):
        _advance(definition, aggregate_model, obj.pk, record_history=True)
    obj.refresh_from_db()
    assert obj.workflow_state == "draft"
    assert obj.workflow_version == 0


@pytest.mark.django_db(transaction=True)
def test_audit_failure_rolls_back_state_and_history(aggregate_model, definition):
    obj = aggregate_model.objects.create(owner_key="tenant1", workflow_state="draft")

    def broken_audit(event):
        raise RuntimeError("audit write failed")

    with pytest.raises(RuntimeError, match="audit write failed"):
        _advance(
            definition,
            aggregate_model,
            obj.pk,
            record_history=True,
            audit_hook=broken_audit,
        )
    obj.refresh_from_db()
    assert obj.workflow_state == "draft"
    assert not WorkflowTransitionHistory.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_history_and_audit_opt_in(aggregate_model, definition):
    obj = aggregate_model.objects.create(owner_key="tenant1", workflow_state="draft")
    events = []
    event = _advance(definition, aggregate_model, obj.pk, audit_hook=events.append)
    assert events == [event]
    assert not WorkflowTransitionHistory.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_authorizer_required(aggregate_model, definition):
    obj = aggregate_model.objects.create(owner_key="tenant1", workflow_state="draft")
    with pytest.raises(TypeError, match="authorize"):
        _advance(definition, aggregate_model, obj.pk, authorize=None)
    obj.refresh_from_db()
    assert obj.workflow_version == 0


@pytest.mark.django_db(transaction=True)
def test_postgresql_concurrent_double_transition(aggregate_model, definition):
    if connection.vendor != "postgresql":
        pytest.skip("Row-lock concurrency requires PostgreSQL")
    obj = aggregate_model.objects.create(owner_key="tenant1", workflow_state="draft")
    barrier = Barrier(2)

    def worker():
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            try:
                return _advance(definition, aggregate_model, obj.pk, record_history=True)
            except StaleTransition:
                return "stale"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker) for _ in range(2)]
        results = [f.result(timeout=20) for f in futures]
    assert sum(r == "stale" for r in results) == 1
    assert sum(r != "stale" for r in results) == 1
    assert WorkflowTransitionHistory.objects.count() == 1


@pytest.fixture
def inherited_models():
    """Three-level multi-table inheritance: the workflow columns live on the root table."""
    with isolate_apps("apps.workflows"):

        class TestRootAggregate(WorkflowStateMixin):
            owner_key = models.CharField(max_length=64)
            approvable = models.BooleanField(default=True)

            class Meta:
                app_label = "workflows"

        class TestMiddleAggregate(TestRootAggregate):
            note = models.CharField(max_length=64, default="")

            class Meta:
                app_label = "workflows"

        class TestLeafAggregate(TestMiddleAggregate):
            label = models.CharField(max_length=64, default="")

            class Meta:
                app_label = "workflows"

        class TestLeafProxy(TestLeafAggregate):
            class Meta:
                app_label = "workflows"
                proxy = True

        created = (TestRootAggregate, TestMiddleAggregate, TestLeafAggregate)
        with connection.schema_editor() as editor:
            for model in created:
                editor.create_model(model)
        try:
            yield TestLeafAggregate, TestLeafProxy
        finally:
            with connection.schema_editor() as editor:
                for model in reversed(created):
                    editor.delete_model(model)


@pytest.mark.django_db(transaction=True)
def test_parent_links_reach_every_concrete_ancestor_table(inherited_models, aggregate_model):
    leaf, proxy = inherited_models
    expected = {
        "testmiddleaggregate_ptr",
        "testmiddleaggregate_ptr__testrootaggregate_ptr",
    }
    for model in (leaf, proxy):
        links = set(_parent_links(model))
        assert expected <= links
        # Every link resolves to a parent table; nothing else is named.
        assert {
            model._meta.get_field(link.split("__")[0]).remote_field.model._meta.db_table
            for link in links
        } <= {"workflows_testmiddleaggregate", "workflows_testrootaggregate"}
    assert list(_parent_links(aggregate_model)) == []
    if connection.vendor == "postgresql":
        with transaction.atomic():
            sql = str(leaf.objects.select_for_update(of=("self", *_parent_links(leaf))).query)
        assert sql.endswith(
            'FOR UPDATE OF "workflows_testleafaggregate", "workflows_testmiddleaggregate",'
            ' "workflows_testrootaggregate"'
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("use_proxy", [False, True])
def test_inherited_state_transition_and_stale_version(inherited_models, definition, use_proxy):
    model = inherited_models[use_proxy]
    obj = model.objects.create(owner_key="tenant1", workflow_state="draft")
    _advance(definition, model, obj.pk, record_history=True)
    obj.refresh_from_db()
    assert (obj.workflow_state, obj.workflow_version) == ("approved", 1)
    with pytest.raises(StaleTransition):
        _advance(definition, model, obj.pk)
    obj.refresh_from_db()
    assert (obj.workflow_state, obj.workflow_version) == ("approved", 1)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first, second", [("root", "leaf"), ("leaf", "root"), ("leaf", "leaf")])
def test_postgresql_inherited_state_concurrent_double_transition(
    inherited_models, definition, first, second
):
    """The state/version columns sit on a parent table: its row must be locked too.

    Locking only the child row lets a transition through the child queryset run
    next to one through the parent queryset; the parent UPDATE (pk IN (...)) then
    carries no version predicate and both win.
    """
    if connection.vendor != "postgresql":
        pytest.skip("Row-lock concurrency requires PostgreSQL")
    leaf, _ = inherited_models
    models_by_name = {"leaf": leaf, "root": leaf._meta.get_parent_list()[-1]}
    assert models_by_name["root"].__name__ == "TestRootAggregate"
    obj = leaf.objects.create(owner_key="tenant1", workflow_state="draft")
    start, both_locked = Barrier(2), Barrier(2)

    def authorize(actor, aggregate):
        # Reached with the row lock held. Unfixed, both workers meet here; fixed,
        # the second is still waiting for the lock and the barrier times out.
        try:
            both_locked.wait(timeout=2)
        except BrokenBarrierError:
            pass
        return aggregate.owner_key == "tenant1"

    def worker(model):
        def run():
            close_old_connections()
            try:
                start.wait(timeout=10)
                try:
                    return _advance(
                        definition, model, obj.pk, record_history=True, authorize=authorize
                    )
                except StaleTransition:
                    return "stale"
            finally:
                connections.close_all()

        return run

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker(models_by_name[name])) for name in (first, second)]
        results = [f.result(timeout=20) for f in futures]
    assert both_locked.broken
    assert sum(r == "stale" for r in results) == 1
    assert sum(r != "stale" for r in results) == 1
    assert WorkflowTransitionHistory.objects.count() == 1
    obj.refresh_from_db()
    assert (obj.workflow_state, obj.workflow_version) == ("approved", 1)


@pytest.fixture
def joined_models():
    with isolate_apps("apps.workflows"):

        class TestReviewer(models.Model):
            name = models.CharField(max_length=64)

            class Meta:
                app_label = "workflows"

        class TestJoinedAggregate(WorkflowStateMixin):
            owner_key = models.CharField(max_length=64)
            approvable = models.BooleanField(default=True)
            reviewer = models.ForeignKey(TestReviewer, null=True, on_delete=models.PROTECT)

            class Meta:
                app_label = "workflows"

        with connection.schema_editor() as editor:
            editor.create_model(TestReviewer)
            editor.create_model(TestJoinedAggregate)
        try:
            yield TestJoinedAggregate, TestReviewer
        finally:
            with connection.schema_editor() as editor:
                editor.delete_model(TestJoinedAggregate)
                editor.delete_model(TestReviewer)


@pytest.mark.django_db(transaction=True)
def test_joined_scope_locks_only_the_aggregate_row(joined_models, definition):
    """select_related over a nullable FK is an outer join PostgreSQL cannot lock."""
    aggregate_model, reviewer_model = joined_models
    reviewer = reviewer_model.objects.create(name="reviewer")
    scope = aggregate_model.objects.select_related("reviewer").filter(owner_key="tenant1")
    for linked in (None, reviewer):
        obj = aggregate_model.objects.create(
            owner_key="tenant1", workflow_state="draft", reviewer=linked
        )
        _advance(definition, aggregate_model, obj.pk, queryset=scope, record_history=True)
        obj.refresh_from_db()
        assert (obj.workflow_state, obj.workflow_version) == ("approved", 1)
    assert WorkflowTransitionHistory.objects.count() == 2


@pytest.mark.django_db(transaction=True)
def test_postgresql_joined_scope_does_not_lock_related_rows(joined_models, definition):
    if connection.vendor != "postgresql":
        pytest.skip("Row-lock scope requires PostgreSQL")
    aggregate_model, reviewer_model = joined_models
    reviewer = reviewer_model.objects.create(name="reviewer")
    obj = aggregate_model.objects.create(
        owner_key="tenant1", workflow_state="draft", reviewer=reviewer
    )
    # An inner join is lockable, so without of=("self",) the reviewer row is locked too.
    scope = aggregate_model.objects.select_related("reviewer").filter(reviewer__isnull=False)

    def probe(actor, aggregate):
        def locked_probe():
            close_old_connections()
            try:
                with transaction.atomic():
                    return (
                        reviewer_model.objects.select_for_update(nowait=True).get(pk=reviewer.pk).pk
                    )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(locked_probe).result(timeout=10) == reviewer.pk
        return True

    _advance(definition, aggregate_model, obj.pk, queryset=scope, authorize=probe)
    obj.refresh_from_db()
    assert obj.workflow_version == 1


class _ReplicaReadRouter:
    """Reads go to an alias that must never be used for the locking transaction."""

    def db_for_read(self, model, **hints):
        return "replica"

    def db_for_write(self, model, **hints):
        return "default"


@pytest.mark.django_db(transaction=True)
def test_transaction_uses_the_write_alias_under_a_router(aggregate_model, definition, monkeypatch):
    obj = aggregate_model.objects.create(owner_key="tenant1", workflow_state="draft")
    monkeypatch.setattr(router, "routers", [_ReplicaReadRouter()])
    assert aggregate_model.objects.all().db == "replica"
    _advance(definition, aggregate_model, obj.pk, record_history=True)
    monkeypatch.undo()
    obj.refresh_from_db()
    assert (obj.workflow_state, obj.workflow_version) == ("approved", 1)
    assert WorkflowTransitionHistory.objects.count() == 1
