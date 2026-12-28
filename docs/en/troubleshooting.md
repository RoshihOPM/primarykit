# Troubleshooting a generated project

**Language:** English · [Русский](../troubleshooting.md) · [Getting started](getting-started.md) · [Docs index](README.md)

Each entry below is a failure you can hit while following the quick start. The messages are the real ones printed by a generated project.

## `ModuleNotFoundError: No module named 'django'`

```text
$ python manage.py migrate
ModuleNotFoundError: No module named 'django'
```

The dependencies live in the project's `.venv`, which a bare `python` does not use. Prefix the command with `uv run` (or activate `.venv` first):

```bash
uv sync --locked
uv run python manage.py migrate
```

The same applies to `uv run python -m apps.core.cli …` and `uv run pytest`. Only the static `apps.core.doctor` runs without Django, and it still needs Python 3.13.

## 401 `Authentication credentials were not provided.`

```json
{"error":{"status":401,"details":{"detail":"Authentication credentials were not provided."}}}
```

The API uses JWT and almost every endpoint requires it. Log in and send the access token:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/auth/login/ \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@example.test","password":"<your password>"}'
curl http://127.0.0.1:8000/api/v1/users/me/ -H 'Authorization: Bearer <access token>'
```

The header must be exactly `Authorization: Bearer <access>`; use the `access` value of the login response, not `refresh`. No account yet? Create one with `uv run python manage.py createsuperuser`.

## 403 `Public registration is disabled.`

```json
{"error":{"status":403,"details":{"detail":"Public registration is disabled."}}}
```

`POST /api/v1/auth/register/` is off by default. Create the first account with `uv run python manage.py createsuperuser`. To open self-registration set `ALLOW_PUBLIC_REGISTRATION=true` in `.env` and restart Django; do that only after email verification and abuse protection are configured (see [Users](../users-architecture.md)).

## `No installed app with label 'organizations'.`

```text
$ uv run python manage.py makemigrations users audit storage organizations catalog inventory
No installed app with label 'catalog'.
No installed app with label 'organizations'.
```

You passed a label of a module that was not copied into this project. The generator copies only the selected modules and their **required** dependencies; optional integrations are not added. In particular `--apps inventory` alone creates a standalone project without Catalog and Organizations.

Take the labels from the project instead of typing them:

```bash
uv run python -m apps.core.migration_plan
uv run python manage.py makemigrations $(uv run python -m apps.core.migration_plan)
```

If you wanted the tenant schema, regenerate the project with `--apps organizations catalog inventory` **before** creating any migration; see the [project generator](../project-generator.md).

## Port 5432 is already in use when a second project starts its database

Every generated `compose.yaml` publishes PostgreSQL as `127.0.0.1:${POSTGRES_PORT:-5432}:5432`, and `.env.example` sets `POSTGRES_PORT=5432`. Two projects (or a project and a locally installed PostgreSQL) therefore compete for the same host port, and `docker compose up -d db` of the second one fails to bind it.

Either stop the first database (`docker compose stop db` in that project), or give the second project its own port in **both** places of its `.env`:

```dotenv
POSTGRES_PORT=5433
DATABASE_URL=postgresql://primarykit:primarykit_dev@127.0.0.1:5433/primarykit
```

`APP_PORT` (default `8000`) works the same way for the `api` service.

## Client CI fails at "Migrations are committed"

The generated `.github/workflows/ci.yaml` never creates migrations. Its step *Migrations are committed* runs `makemigrations --check --dry-run` for the labels printed by `apps.core.migration_plan` and fails with:

```text
Models and committed migrations differ. Run 'uv run python manage.py makemigrations <labels>', review the result and commit your migrations. CI does not generate them.
```

This is expected for a fresh project and after every model change. Run the printed command locally, review the files under `apps/*/migrations/`, commit them and push. Never add a `makemigrations` step to CI or to a production deploy.

## Still stuck

Run `uv run python -m apps.core.doctor --strict` ([codes](../doctor.md)) and check `docker compose ps` and `DATABASE_URL`. `relation ... does not exist` means migrations were not created or applied for a newly added module.
