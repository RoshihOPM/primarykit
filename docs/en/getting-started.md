# Getting started with PrimaryKit

**Language:** English · [Русский](../getting-started.md) · [Documentation index](README.md)

PrimaryKit **copies source code** into a new self-contained Django/DRF backend. It does not provision cloud infrastructure or provide a hosted API. Work from a trusted PrimaryKit checkout.

## Prerequisites

- Python **3.15** (3.13 and 3.14 also work), Git, [uv](https://docs.astral.sh/uv/).
- PostgreSQL **17**; Docker Compose is convenient for the local example.
- A separate target directory that does not exist yet.

## 1. Generate and launch a minimal backend

```bash
git clone https://github.com/RoshihOPM/primarykit.git
cd primarykit
uv sync --locked --all-groups
uv run python scripts/new_project.py ../my-api --name my-api --git-init

cd ../my-api
cp .env.example .env
docker compose up -d db
uv sync --locked --all-groups
uv run python -m apps.core.doctor --strict
uv run python manage.py makemigrations users --noinput
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

Open `/health/live/` and `/api/docs/` (Swagger in local/debug mode). On Windows PowerShell use `Copy-Item .env.example .env`. Set a unique local `DJANGO_SECRET_KEY` and inspect `DATABASE_URL`; never commit real secrets.

**Commit the generated `apps/*/migrations/` files to the new client's Git repository.** The source catalog ships no migration history for modules with `migration_policy="client"`; the only exception is `tasks` (`migration_policy="bundled"`), whose reviewed history is copied as-is and must not be regenerated. Do not delete or regenerate existing production migrations during an upgrade.

### First authenticated request

`createsuperuser` asks for an email and a password. That is how you get the first account: **public registration is disabled by default**, and `POST /api/v1/auth/register/` answers 403 `Public registration is disabled.` until you set `ALLOW_PUBLIC_REGISTRATION=true` in `.env` (enable it only after configuring email verification and abuse prevention).

The API uses JWT. In a second terminal, while `runserver` is running:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/auth/login/ \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@example.test","password":"<your password>"}'
# -> {"refresh":"...","access":"..."}
curl http://127.0.0.1:8000/api/v1/users/me/ -H 'Authorization: Bearer <access token>'
# -> {"id":"...","email":"admin@example.test","email_verified":true,...}
```

The same request without the `Authorization` header returns 401. If something fails, see [troubleshooting](troubleshooting.md).

## 2. Generate a backend with business modules

```bash
cd ../primarykit
uv run python scripts/new_project.py ../shop-api --name shop-api \
  --apps catalog inventory orders sales payments statistics audit --git-init
cd ../shop-api
cp .env.example .env
docker compose up -d db
uv sync --locked --all-groups
uv run python manage.py makemigrations users catalog inventory orders sales payments audit
uv run python manage.py migrate
uv run python -m apps.core.doctor --strict
uv run pytest
```

The example is **owner-scoped**: Catalog and Inventory are standalone, Orders/Sales/Payments are not multi-tenant commerce, and a Sale does not automatically deduct stock. Choose `--apps organizations catalog inventory` to enable tenant-specific Catalog and Inventory **before** generating the first migrations. A populated schema cannot safely switch modes by toggling a setting.

The generator resolves mandatory dependencies. It will not silently install optional infrastructure dependencies, apply migrations or modify a running application.

## 3. Source-only generator and module authoring tools

```bash
# Source repository only:
uv run python scripts/new_project.py --list-presets
uv run python scripts/new_project.py ../preview --name preview-api --preset marketplace --dry-run
uv run python scripts/module_scaffold.py create reviews --requires users --dry-run
uv run python scripts/module_scaffold.py graph --format dot > module-graph.dot
```

Presets choose a set of copied features; inspect the CLI output and selected modules before using them as a client architecture. Dry-run must not create the target directory. The scaffold creates `apps/<name>/manifest.py`, an AppConfig and starter tests **in the source catalog**; it is absent from generated client repos and contains no business code.

Read [generator details](../project-generator.md), [scaffold](module-scaffold.md) and [dependency graph](modules.md).

### Running the source catalog itself (maintainers only)

> **Use a separate throwaway clone.** `makemigrations` leaves untracked files in `apps/*/migrations/`. While they exist the generator treats `apps/` as dirty: new projects get `source_commit: null` and empty `module_source_refs` in `primarykit-origin.json`, so their later three-way upgrades need manual review. Never generate client projects from a clone where you ran these commands, and never commit those migrations to the catalog.

```bash
git clone https://github.com/RoshihOPM/primarykit.git primarykit-dev
cd primarykit-dev
cp .env.example .env
uv sync --locked
docker compose up -d db
# Labels of every module with client-owned migrations, derived from the manifests:
uv run python -m apps.core.migration_plan
uv run python manage.py makemigrations $(uv run python -m apps.core.migration_plan)
uv run python manage.py migrate
uv run python manage.py runserver
```

Do not type the labels by hand: the catalog has 23 modules with client-owned models and the list changes. `tasks` is not in it; its bundled migrations are already in the repository and are applied by plain `migrate`.

## 4. Add a trusted module to an existing generated project

```bash
cd ../my-api
uv run python manage.py install_kit_module orders --source ../primarykit --dry-run
uv run python manage.py install_kit_module orders --source ../primarykit
uv run python manage.py makemigrations orders
uv run python manage.py migrate
```

`--dry-run` prints the installation plan and writes nothing to the project: the
dependency closure in install order; the files and routes each new module adds;
for already present modules, the source files that differ from yours or are
`missing` from it (the installer leaves those modules as they are);
manifest-declared env variables, middleware, throttle rates and job handlers;
migration policy, follow-up commands and `CATALOG_MODE` / `INVENTORY_MODE`
pins. It runs the same checks as the real installation and fails when that would
refuse. Add `--json` for machine-readable output. The plan does not cover Python
packages, settings that `config/settings/base.py` reads on its own (for example
`REDIS_CACHE_*`, `CELERY_*`), or optional routes of already present modules that
the new ones switch on. A generated project shows a few source-only `core` tests
as `missing`, and `storage` installed without `organizations` shows two tests the
installer leaves out on purpose; that is expected.

For example, `install_kit_module privacy --source ../primarykit --dry-run` in a
project generated with `--apps tasks`:

```text
Will install: audit, privacy
Dry run: nothing was written to the project.

Dependency closure, in install order:
  core: present (migrations: none)
  notifications: present (migrations: none)
  users: present (migrations: client)
  audit: install (migrations: client)
  tasks: present (migrations: bundled)
  privacy: install (migrations: client)

core: already present. The real command leaves it as it is (see scripts/module_upgrade.py in the kit).
  missing: apps/core/tests/test_doctor.py
  missing: apps/core/tests/test_module_scaffold.py
  missing: apps/core/tests/test_module_upgrade.py
  missing: apps/core/tests/test_project_generator.py

audit: creates 13 files
  apps/audit/__init__.py
  apps/audit/admin.py
  apps/audit/apps.py
  apps/audit/domain.py
  apps/audit/manifest.py
  apps/audit/models.py
  apps/audit/serializers.py
  apps/audit/services.py
  apps/audit/statistics.py
  apps/audit/tests/__init__.py
  apps/audit/tests/test_audit.py
  apps/audit/urls.py
  apps/audit/views.py
  route api/v1/admin/audit/

privacy: creates 8 files
  apps/privacy/__init__.py
  apps/privacy/apps.py
  apps/privacy/domain.py
  apps/privacy/manifest.py
  apps/privacy/models.py
  apps/privacy/services.py
  apps/privacy/tests/__init__.py
  apps/privacy/tests/test_retention.py
  job handler privacy.execute = apps.privacy.services.process_retention_job

Also updates: primarykit-origin.json

After installing, restart Django.
Then run:
  python manage.py makemigrations audit privacy
  python manage.py migrate
```

This command copies the required module closure from **trusted** source and does not overwrite an existing module. For generated clients with provenance metadata, it atomically records initial SHA-256 file snapshots for each newly installed module. Recheck the schema, routes, access policies and tests before deploying. **Commit the generated migrations: the client's CI only checks them (`makemigrations --check --dry-run`) and never generates them.** Installing into arbitrary third-party Django projects is not a supported promise.

Before anything is copied, the installer checks every selected module the way the generator does, and installs nothing if a check fails:

- each `manifest.py` is validated statically by **this project's own** `apps/core`; a manifest using fields your `apps/core` does not know is refused — upgrade `apps/core` first;
- symlinks inside the selected module folders are refused, never followed;
- `migrations/` is copied only for `migration_policy="bundled"` modules (a bundled module without migration files is refused). For `client` modules the source migrations are skipped: run `makemigrations` and commit the result. The final message lists which modules need `makemigrations` and which ship their history;
- `primarykit-origin.json`, when present, records the module's migration policy, and its source commit only if the source is a clean Git root whose committed files equal the copied bytes. A dirty or non-Git source still installs, but without a source ref, so later three-way upgrades of that module need manual review.

Clients generated from an older kit keep their old installer: copy `apps/core/management/commands/install_kit_module.py` (and a matching `apps/core/doctor.py`) by hand to get these checks.

For upstream changes use the **read-only** module upgrade checker and review modifications and migration diffs in each generated client. No automatic update or production migration is provided.

## 5. Validate the generated backend

```bash
uv run python -m apps.core.doctor --strict
uv run ruff check .
uv run ruff format --check .
uv run python manage.py check --settings=config.settings.test
uv run pytest
```

The doctor is a static offline check; it does not test database transactions or deployment security. For modules involving payments, tenant access, concurrency, realtime, legal retention or a scheduler, run their PostgreSQL integration tests and perform a deployment-specific review.

See [troubleshooting](troubleshooting.md), [production checklist](operations.md), [architecture](architecture.md), and [module catalog](modules.md).
