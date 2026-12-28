# Privacy retention and legal holds (#51)

**Language:** English · [Русский](../privacy-retention.md) · [Docs index](README.md)

`apps/privacy` is an **opt-in client-directed retention coordinator** supporting `redact`, `anonymize`, and `delete` requests, dry-run, grace periods, legal holds, idempotency and audit. It requires `audit` and `tasks`. It does **not** implement generic cascading deletion or infer regulatory retention rules.

## Client policy contract

In **trusted client settings**, define `PRIVACY_RETENTION_POLICIES` per subject kind/code: allowed actions, a grace interval (0–3650 days), and an allowlisted `handler` import path such as `apps.customers.privacy.redact_customer`. The handler is called with `scope, kind, subject_id, action`; it must operate on the client's own authorized records, preserve required financial evidence, be idempotent and keep DB mutations transactional. A handler **must raise on failure**: its return value is ignored, so any normal return (including `False` or `None`) marks the request `completed`.

The service offers `preview`, `request_retention`, `execute_manually`, `set_legal_hold`, `release_legal_hold`, `cancel_request`. Admin commands require an active superuser **inside the service**. There is **no public HTTP endpoint**. Callers must additionally enforce their client business and access rules. Public commands always use the server clock; `preview`, `request_retention` and `execute_manually` take no `now` argument, so a caller cannot shorten the grace window. A manual execution records the administrator as the actor of `privacy.completed`; a background execution records `actor=None`.

Dry-run never changes DB state. `request_retention` stores a pending request. Legal hold prevents execution; relevant transitions generate Audit records without old/new PII values. A policy fingerprint is revalidated before work so changed policy/handler definitions cannot silently execute previous requests. Competing commands use PostgreSQL locks; retry delivery from Tasks is at least once.

A subject has **one** legal hold slot with one reason code (`legal`, `regulatory` or `dispute`). Repeating `set_legal_hold` with the same reason is idempotent; a different reason while a hold is active is rejected with `ValueError` and changes nothing, because one release would otherwise drop two independent holds. `release_legal_hold(..., reason=...)` requires the reason and releases only the matching hold; a mismatch fails closed. `privacy.hold.released` records the released reason. Several simultaneous independent holds per subject would need a client-owned schema change (a table of hold records); the module does not provide it.

A hold reason cannot be replaced in one command. To change it, release and re-place the hold **inside one `transaction.atomic()` block**:

```python
with transaction.atomic():
    release_legal_hold(scope=scope, kind=kind, subject_id=subject_id, reason="legal", actor=admin)
    set_legal_hold(scope=scope, kind=kind, subject_id=subject_id, reason="dispute", actor=admin)
```

Two separate calls leave a window without a hold: with automation on and the grace period over, the release queues the job and a worker can erase or anonymize between the two calls. Inside one transaction the `PrivacySubject` row lock is held until commit; the worker waits for it and then sees the new hold and the new `revision`, so the stale job does not run.

## Enabling background execution

`PRIVACY_AUTO_EXECUTION_ENABLED=False` is the default. Only a real `bool` is accepted: the string `"False"`, `1`, `None` or any other value raises `ImproperlyConfigured` instead of being read by truthiness, so convert an environment variable explicitly in client settings. After a legal/security review and tested client handler, explicitly enable it for **new** requests and run the `run_background_jobs` worker. Turning it on does not retroactively process old pending manual requests. Turning it off causes previously queued auto jobs to refuse execution and may lead to retries/failed tasks.

Releasing a legal hold follows the same rule. The request returns to `pending` and is queued **only** when the flag is on now and the request still has the Tasks job queued at its creation (key `<request_id>:0` in the `privacy` namespace). A request created while the flag was off, created under an active hold, or whose `tasks.BackgroundJob` row was pruned stays manual after the release and needs `execute_manually`. Keep `privacy.execute` job rows while a request is active if you rely on automatic continuation.

```bash
uv run python scripts/new_project.py ../privacy-api --name privacy-api --apps privacy
cd ../privacy-api
uv run python manage.py makemigrations users audit tasks privacy
uv run python manage.py migrate
```

Side effects such as third-party API calls, mail or S3 deletion must use separate durable, idempotent workflows. Backups, logs, archives and mandatory record retention require their own legal policies. Executed anonymization should not be assumed reversible.

[Detailed source reference (RU)](../privacy-retention.md).
