# New Project Generator — v0.1

**Язык:** Русский · [English quick start](en/getting-started.md) · [Оглавление](README.md)


## Goal

Create a **completely independent Django repository** from PrimaryKit without pip-installed shared packages or source-catalog migration history. Module source is physically copied; later upgrades require a human review.

## Usage

```bash
uv run python scripts/new_project.py ../automarket --name automarket --apps rbac audit storage --git-init
cd ../automarket
cp .env.example .env
uv sync --locked
uv run python manage.py makemigrations users audit storage
uv run python manage.py migrate
uv run pytest
```

For minimal API:

```bash
uv run python scripts/new_project.py ../crm-api --name crm-api --git-init
```

Always copied: `core`, `users`, `notifications`. Optional: см. [полный каталог модулей](modules.md), включая chat/realtime, privacy, workflows, quotas, storage и другие. Генератор разрешает зависимости по manifest; перечисление выше не является полным.

`users` currently depends on `notifications` because account verification uses its email transport. Audit is optional (core facade is a no-op when not installed). Storage depends only on Users and works without Organizations; RBAC depends on Users. Catalog and Inventory work in standalone mode without other business modules. To start in tenant mode, select Organizations alongside Catalog (and Catalog plus Organizations alongside Inventory). The generator pins the schema mode before migrations.

## What generator does

- Copies the source template excluding `.git`, `.env`, caches, local media, venv, the generator itself and `migrations/` folders — except for modules whose manifest declares `migration_policy="bundled"` (currently only `tasks`), whose reviewed migration history is copied as-is.
- Copies only the selected module directories under `apps/`. Nothing is pruned from settings or URL files: `INSTALLED_APPS` and routes are discovered at startup from each copied `apps/<name>/manifest.py`, so an omitted module simply is not there.
- Writes the generated README and the project name in both `pyproject.toml` and `uv.lock`.
- Writes the client's `.github/workflows/ci.yaml` from the dedicated template `scripts/templates/client-ci.yaml` (not from the source workflow): `uv sync --locked --all-groups`, `uv run python -m apps.core.doctor --strict`, Ruff lint/format, then on a PostgreSQL 17 service `makemigrations --check --dry-run`, `manage.py check` and `pytest --ds=config.settings.postgres_test`, with `permissions: contents: read`. The file names no optional module, so it is identical for every selection and is client-owned afterwards.
- Client CI never generates migrations. Until the client commits its own migrations, the "Migrations are committed" step fails and prints the `makemigrations` command to run; this is intended.
- Source-only files stay upstream: nothing else from `.github/`, no `README.ru.md`, policies or maintainer playbook. Relative Markdown links to files that were not copied are reduced to their link text, so the copied docs contain no broken relative links.
- Writes `primarykit-origin.json` with the copied modules, source version, source commit (see below), per-module file fingerprints, migration policies and pinned Catalog/Inventory schema modes.
- `--git-init` initializes local Git history on main; no GitHub remote is created and no push is performed.

## Optional Redis Cache and Celery adapters

`--apps cache` and `--apps celery_tasks` are independent selections, do not create a dependency on the source kit or require `tasks`.
The generator includes `compose.redis.yaml` for Redis/Celery selections and `compose.celery.yaml` + `compose.celery.prod.yaml` only for Celery. Client projects opt into third-party packages explicitly (`uv add 'redis>=8,<9'` (cache-only), `uv add 'celery>=5.6,<6'` (RabbitMQ-only), or `uv add 'celery[redis]>=5.6,<6' 'redis>=6.2,<6.5'` (Redis result backend)) and commit their **own** lockfile. These adapters have no migrations. See [cache](redis-cache.md) and [Celery](celery-rabbitmq.md).

## Detached project verification

```bash
cd ../automarket
uv run python -m apps.core.doctor --strict
```

The doctor is included in copied `apps/core/` and never imports/contacts PrimaryKit. The generator also runs these static checks before returning. This is a preflight, not a substitute for Django migrations, PostgreSQL tests or client business review. See [independent projects](independent-projects.md), [doctor](doctor.md) and [architecture recipes](architecture-recipes.md).

## Safety / limitations

- Refuses existing destinations and directories inside PrimaryKit.
- Does not execute migrations, install dependencies, provision infrastructure, deploy, or upload anything to GitHub.
- Projects own migrations and must commit them. Never remove existing migration history when updating modules.
- Omitted app documentation remains as an upstream reference; the generated README and installed app list define actual capabilities.
- Template drift intentionally fails rather than silently producing an invalid project.
- `primarykit-origin.json` records the kit package version (`source_version`) and, automatically, the exact Git commit as `source_commit` plus per-module `module_source_refs` — but only when the source `apps/` tree is clean (no uncommitted or untracked changes). For a dirty or non-Git source `source_commit` is `null` and `module_source_refs` is empty; later three-way upgrades then need manual review. Generate from a clean checkout when you want deterministic provenance.
- `uv.lock` virtual root package name is replaced; CI verifies locked sync on generated project.

## Generate a tenant-scoped warehouse system

```bash
uv run python scripts/new_project.py ../warehouse-api --name warehouse-api --apps organizations catalog inventory audit storage --git-init
cd ../warehouse-api
cp .env.example .env
uv sync --locked --all-groups
uv run python manage.py makemigrations users audit storage organizations catalog inventory
uv run python manage.py migrate
uv run pytest
```

The tenant schema is chosen by the selection itself: `organizations catalog inventory` together make the generator pin `CATALOG_MODE = "tenant"` and `INVENTORY_MODE = "tenant"` before the first migration. `--apps inventory` alone (for example `--apps inventory audit storage`) produces a **standalone** project with no Catalog/Organizations FKs and without those apps; `makemigrations … organizations catalog …` then fails there with `No installed app with label 'organizations'`. Print the labels of the current project with `uv run python -m apps.core.migration_plan`.
`--apps storage` alone creates owner-private `/api/v1/files/` endpoints, without Organizations. If you also select Organizations, the generator adds `/api/v1/organizations/{org_id}/files/`. The two scopes use the same Storage service with separate authorization policies.
Standalone `--apps catalog` has no Organizations dependency. Tenant API routes are scoped as
`/api/v1/organizations/{org_id}/catalog/` and `/inventory/`.
Creating a company via `POST /api/v1/organizations/` is the first step.

**Storage schema change:** Storage holds an optional opaque `organization_id` UUID rather than a foreign key to another bounded context. Unscoped personal rows use null. Organization-scoped rows must always pass active membership checks; never trust a user-supplied organization id. Existing clients require a reviewed migration from the old mandatory FK, and must preserve their committed migration history.

**Client upgrade warning:** copying a newer kit module into a pre-existing
database requires an explicit data-migration plan. Never assign all existing
products, warehouses or movements to an arbitrary company. Follow the
Catalog and Inventory architecture migration playbooks.

## Copy an additional module into an existing generated project

```bash
# Run inside the generated project; an independent copied module also works via file copy:
uv run python manage.py install_kit_module storage --source ../primarykit
uv run python manage.py makemigrations storage
uv run python manage.py migrate

# Inventory has no required submodules besides the baseline, so only apps/inventory is copied:
uv run python manage.py install_kit_module inventory --source ../primarykit --dry-run
uv run python manage.py install_kit_module inventory --source ../primarykit
uv run python manage.py makemigrations inventory
uv run python manage.py migrate
```

The installer copies a module plus its **required** (`requires`) dependencies only. `inventory` requires just `users`, so `--dry-run` prints `Will install: inventory`; Catalog and Organizations are optional integrations and are not copied. In a project generated without them `INVENTORY_MODE` is pinned to `standalone`, so this path gives standalone Inventory. Tenant mode cannot be reached this way: the installer never changes `CATALOG_MODE` / `INVENTORY_MODE`. To get tenant Inventory, choose the modes first — generate the project with `--apps organizations catalog inventory`, or, in a project that has never had Catalog/Inventory, set both modes in `config/settings/base.py` **before installing them** and install the three modules one at a time (the command takes one module name):

```bash
# config/settings/base.py: CATALOG_MODE = "tenant" and INVENTORY_MODE = "tenant"
uv run python manage.py install_kit_module organizations --source ../primarykit
uv run python manage.py install_kit_module catalog --source ../primarykit
uv run python manage.py install_kit_module inventory --source ../primarykit
uv run python -m apps.core.doctor --strict
uv run python manage.py makemigrations organizations catalog inventory
uv run python manage.py migrate
```

On first installation the installer records the mode it finds in settings into `schema_modes` of `primarykit-origin.json` and never rewrites an existing pin; the doctor reports `schema_mode_changed` if settings and the pin later disagree.

Modules are detected by the presence of `apps/<name>/manifest.py`. No `INSTALLED_APPS` or `config/urls.py` edits are necessary. Source checkout must be trusted; never copy unreviewed code into a production server. The installer is an explicit filesystem operation; it does **not** perform migrations, deploy, install external pip dependencies or overwrite an existing module. Restart running Django processes after copying.

Before anything is copied, the installer checks every selected module the way the generator does, and installs nothing if a check fails:

- each `manifest.py` is validated statically by **this project's own** `apps/core`; a manifest using fields your `apps/core` does not know is refused — upgrade `apps/core` first;
- symlinks inside the selected module folders are refused, never followed;
- `migrations/` is copied only for `migration_policy="bundled"` modules (a bundled module without migration files is refused). For `client` modules the source migrations are skipped: run `makemigrations` and commit the result. The final message lists which modules need `makemigrations` and which ship their history;
- `primarykit-origin.json`, when present, records the module's migration policy, and its source commit only if the source is a clean Git root whose committed files equal the copied bytes. A dirty or non-Git source still installs, but without a source ref, so later three-way upgrades of that module need manual review.

Clients generated from an older kit keep their old installer: copy `apps/core/management/commands/install_kit_module.py` (and a matching `apps/core/doctor.py`) by hand to get these checks.

**Schema boundary:** standalone Inventory and Catalog now have their own models and require no other business modules. The original tenant implementation still requires Catalog and Organizations when enabled; installing another app later does not silently flip the persisted model mode. See ADR 0005.

For copied modules that already have historical migrations, preserve them. For source-catalog modules without migrations, generate migrations **once in the new project** and commit them. Never regenerate the initial migrations of a running client.

## Fully independent Catalog / Inventory (schema modes)

```bash
uv run python scripts/new_project.py ../catalog-alone --name catalog-alone --apps catalog
uv run python scripts/new_project.py ../inventory-alone --name inventory-alone --apps inventory
uv run python scripts/new_project.py ../b2b-stock --name b2b-stock --apps organizations catalog inventory
```

Catalog-only and Inventory-only projects install **no extra business app**. The generator pins `CATALOG_MODE` and `INVENTORY_MODE` to `standalone` in standalone projects. For a selected company-integrated bundle it pins `tenant` before the project's first migration. Do not change a pinned schema mode on a populated database. The original tenant models, routes and branch authorization are preserved for B2B projects.

For an existing generated project that has no Catalog/Inventory, a raw copy or `install_kit_module` installs standalone apps when their modes in settings are `standalone`. Verify these settings before generating migrations. No runtime magic migrates existing rows or connects inventory SKUs to Catalog SKUs.

## Statistics: optional metrics provided by installed modules

```bash
uv run python scripts/new_project.py ../stats-alone --name stats-alone --apps statistics
uv run python scripts/new_project.py ../warehouse-stats --name warehouse-stats --apps statistics inventory
uv run python scripts/new_project.py ../company-stats --name company-stats --apps statistics organizations catalog inventory
```

Statistics adds **no database tables**, and no extra required Catalog/Inventory/Organizations modules. Its local `manifest.py` auto-registers the personal, conditional tenant, and system statistics routes. Installed modules with `statistics.py` provide their own safe metric definitions. Personal and tenant mode providers respect the project's pinned schema choice. See [Statistics architecture](statistics-architecture.md).

## Presets, dry run and compatibility diff

Available starter profiles: `minimal`, `crm`, `marketplace`, `saas`,
`commerce`. Presets select modules, **not** business logic. The commerce
preset is a demonstration only: no payment provider, tax engine or stock
reservation orchestration is configured.

```bash
uv run python scripts/new_project.py --list-presets
uv run python scripts/new_project.py ../my-api --name my-api --preset crm --dry-run
uv run python scripts/new_project.py ../my-api --name my-api --preset crm --apps webhooks
uv run python scripts/module_upgrade.py --project ../my-api --json
```

`--dry-run` prints the dependency closure, schema modes and planned migrations
without creating a project or writing any file. Real generation records baseline
file digests used by the **read-only** upgrade checker.
