# Частые проблемы в сгенерированном проекте

**Язык:** Русский · [English](en/troubleshooting.md) · [Быстрый старт](getting-started.md) · [Оглавление](README.md)

Каждый пункт — сбой, на который можно наткнуться, проходя быстрый старт. Сообщения приведены в том виде, в каком их печатает сгенерированный проект.

## `ModuleNotFoundError: No module named 'django'`

```text
$ python manage.py migrate
ModuleNotFoundError: No module named 'django'
```

Зависимости установлены в `.venv` проекта, а «голый» `python` его не использует. Добавьте перед командой `uv run` (или сначала активируйте `.venv`):

```bash
uv sync --locked
uv run python manage.py migrate
```

То же относится к `uv run python -m apps.core.cli …` и `uv run pytest`. Без Django работает только статический `apps.core.doctor`, но и ему нужен Python 3.13.

## 401 `Authentication credentials were not provided.`

```json
{"error":{"status":401,"details":{"detail":"Authentication credentials were not provided."}}}
```

API использует JWT, и почти все endpoints его требуют. Войдите и передайте access-токен:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/auth/login/ \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@example.test","password":"<ваш пароль>"}'
curl http://127.0.0.1:8000/api/v1/users/me/ -H 'Authorization: Bearer <access-токен>'
```

Заголовок должен быть ровно `Authorization: Bearer <access>`; используйте значение `access` из ответа на логин, а не `refresh`. Учётной записи ещё нет? Создайте её: `uv run python manage.py createsuperuser`.

## 403 `Public registration is disabled.`

```json
{"error":{"status":403,"details":{"detail":"Public registration is disabled."}}}
```

`POST /api/v1/auth/register/` по умолчанию выключен. Первую учётную запись создайте через `uv run python manage.py createsuperuser`. Чтобы открыть самостоятельную регистрацию, задайте в `.env` `ALLOW_PUBLIC_REGISTRATION=true` и перезапустите Django; делайте это только после настройки подтверждения email и защиты от злоупотреблений (см. [Users](users-architecture.md)).

## `No installed app with label 'organizations'.`

```text
$ uv run python manage.py makemigrations users audit storage organizations catalog inventory
No installed app with label 'catalog'.
No installed app with label 'organizations'.
```

В команде указан label модуля, который не был скопирован в этот проект. Генератор копирует только выбранные модули и их **обязательные** зависимости; необязательные интеграции не добавляются. В частности, `--apps inventory` без остального создаёт standalone-проект без Catalog и Organizations.

Берите labels из самого проекта, а не набирайте вручную:

```bash
uv run python -m apps.core.migration_plan
uv run python manage.py makemigrations $(uv run python -m apps.core.migration_plan)
```

Если нужна tenant-схема, сгенерируйте проект заново с `--apps organizations catalog inventory` **до** создания миграций; см. [генератор проектов](project-generator.md).

## Порт 5432 занят, когда второй проект запускает свою базу

Каждый сгенерированный `compose.yaml` публикует PostgreSQL как `127.0.0.1:${POSTGRES_PORT:-5432}:5432`, а в `.env.example` задано `POSTGRES_PORT=5432`. Поэтому два проекта (или проект и локально установленный PostgreSQL) претендуют на один порт хоста, и `docker compose up -d db` второго проекта не может его занять.

Либо остановите первую базу (`docker compose stop db` в том проекте), либо задайте второму проекту свой порт в **обоих** местах его `.env`:

```dotenv
POSTGRES_PORT=5433
DATABASE_URL=postgresql://primarykit:primarykit_dev@127.0.0.1:5433/primarykit
```

`APP_PORT` (по умолчанию `8000`) работает так же для сервиса `api`.

## Клиентский CI падает на шаге «Migrations are committed»

Сгенерированный `.github/workflows/ci.yaml` никогда не создаёт миграции. Шаг *Migrations are committed* выполняет `makemigrations --check --dry-run` для labels из `apps.core.migration_plan` и падает с сообщением:

```text
Models and committed migrations differ. Run 'uv run python manage.py makemigrations <labels>', review the result and commit your migrations. CI does not generate them.
```

Для свежего проекта и после каждого изменения моделей это ожидаемо. Выполните указанную команду локально, просмотрите файлы в `apps/*/migrations/`, закоммитьте их и отправьте в репозиторий. Не добавляйте шаг `makemigrations` ни в CI, ни в production-деплой.

## Если ничего не помогло

Запустите `uv run python -m apps.core.doctor --strict` ([коды](doctor.md)), проверьте `docker compose ps` и `DATABASE_URL`. `relation ... does not exist` означает, что миграции нового модуля не созданы или не применены.
