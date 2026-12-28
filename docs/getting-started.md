# Быстрый старт: от репозитория до собственного API

**Язык:** Русский · [English](en/getting-started.md) · [Оглавление](README.md)


## Что понадобится

Python 3.15 (подходят также 3.13 и 3.14), Git, [uv](https://docs.astral.sh/uv/), Docker + Docker Compose (рекомендуется) или установленный PostgreSQL 17. Проект написан на Django 6.1 и DRF. Для локального интерфейса API достаточно браузера, Swagger включён в debug-настройках.

## Вариант A: создать независимый проект из модулей

```bash
git clone https://github.com/RoshihOPM/primarykit.git
cd primarykit
uv sync --locked

# Минимум: core + users + notifications.
uv run python scripts/new_project.py ../my-api --name my-api --git-init

# Или API для магазина:
uv run python scripts/new_project.py ../shop-api --name shop-api \
  --apps catalog inventory orders sales payments statistics audit \
  --git-init
cd ../shop-api
cp .env.example .env
uv sync --locked
uv run python -m apps.core.doctor --strict
```

Для Windows PowerShell: `Copy-Item .env.example .env`. В `.env` для локального запуска проверьте `DATABASE_URL`, пароль БД и `DJANGO_SECRET_KEY`; не коммитьте секреты. Сгенерированные `pyproject.toml` и `uv.lock` относятся к **новому** проекту.

### Запустить базу и Django

```bash
docker compose up -d db
uv sync --locked
# Для данного примера выбраны следующие app labels:
uv run python manage.py makemigrations users audit catalog inventory orders sales payments
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

Миграции могут включать только реально выбранные приложения: укажи их labels в `makemigrations`, **всегда включая users для custom User**. Statistics не создаёт таблиц. Catalog/Inventory должны иметь выбранный schema mode до первого `makemigrations`. Закоммить сгенерированные файлы `apps/*/migrations/` в репозитории `my-api`.

Проверка:

```bash
curl http://127.0.0.1:8000/health/live/
```

Swagger: `http://127.0.0.1:8000/api/docs/` при `config.settings.local`, если DEBUG включён.

### Первый авторизованный запрос

`createsuperuser` выше спрашивает email и пароль. Это способ получить первую учётную запись: **публичная регистрация по умолчанию выключена**, `POST /api/v1/auth/register/` отвечает 403 `Public registration is disabled.`, пока в `.env` не задано `ALLOW_PUBLIC_REGISTRATION=true` (включайте после настройки подтверждения email и защиты от злоупотреблений).

Авторизация API — JWT. Во втором терминале при запущенном `runserver`:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/auth/login/ \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@example.test","password":"<ваш пароль>"}'
# -> {"refresh":"...","access":"..."}
curl http://127.0.0.1:8000/api/v1/users/me/ -H 'Authorization: Bearer <access-токен>'
# -> {"id":"...","email":"admin@example.test","email_verified":true,...}
```

Без заголовка `Authorization` тот же запрос вернёт 401. Остальные endpoints: [Users API](users-architecture.md). Если что-то не получилось — [частые проблемы](troubleshooting.md).

## Вариант B: запустить исходный каталог для разработки

> **Делайте это только в отдельном одноразовом клоне.** `makemigrations` создаёт в `apps/*/migrations/` неотслеживаемые файлы. Пока они лежат в checkout, генератор считает `apps/` изменённым: в `primarykit-origin.json` новых проектов `source_commit` становится `null`, а `module_source_refs` — пустым, и трёхсторонние обновления таких проектов требуют ручного ревью. Не генерируйте клиентские проекты из клона, в котором выполняли эти команды, и не коммитьте эти миграции в каталог.

```bash
git clone https://github.com/RoshihOPM/primarykit.git primarykit-dev
cd primarykit-dev
cp .env.example .env
uv sync --locked
docker compose up -d db
# Список labels всех модулей с client-owned миграциями берётся из manifest-ов:
uv run python -m apps.core.migration_plan
uv run python manage.py makemigrations $(uv run python -m apps.core.migration_plan)
uv run python manage.py migrate
uv run python manage.py runserver
```

Не перечисляйте labels вручную: в каталоге 23 модуля с client-owned моделями, и список меняется. `tasks` в него не входит — его миграции (`migration_policy="bundled"`) уже лежат в репозитории и применяются обычным `migrate`. В PowerShell сначала сохраните вывод `migration_plan` в переменную и передайте labels через пробел.

**Исходный репозиторий — конструктор.** Готовый backend не содержит runtime-зависимости от PrimaryKit; его исходники, зависимости и бизнес-правила принадлежат отдельному продукту. См. [правила независимости](independent-projects.md) и [doctor](doctor.md).

Миграции модулей с политикой `client` в каталоге намеренно не коммитятся: для разработки они генерируются локально (исключение — bundled-история `tasks`). В клиентском проекте после первого создания и деплоя **никогда не удаляйте и не пересоздавайте миграции без плана**.

```bash
uv run ruff check .
uv run ruff format --check .
uv run python manage.py check --settings=config.settings.test
uv run pytest
```

## Как добавить один модуль позднее

В созданном ранее проекте:

```bash
uv run python manage.py install_kit_module orders --source ../primarykit --dry-run
uv run python manage.py install_kit_module orders --source ../primarykit
uv run python manage.py makemigrations orders
uv run python manage.py migrate
```

`--dry-run` печатает план установки и ничего не записывает в проект:
зависимости в порядке установки; файлы и маршруты, которые добавит каждый новый
модуль; для уже установленных модулей — файлы источника, которые отличаются от
ваших (`differs`) или отсутствуют у вас (`missing`), сами эти модули установщик
не меняет; объявленные в манифестах переменные окружения, middleware, лимиты
запросов и обработчики заданий; политику миграций, следующие команды и
закреплённые `CATALOG_MODE` / `INVENTORY_MODE`. Выполняются те же проверки, что
и при настоящей установке; если она отказала бы, план завершается ошибкой.
`--json` выдаёт то же в машиночитаемом виде. В план не входят Python-пакеты,
настройки, которые `config/settings/base.py` читает сам (например
`REDIS_CACHE_*`, `CELERY_*`), и необязательные маршруты уже установленных
модулей, которые включатся благодаря новым. В сгенерированном проекте несколько
служебных тестов `core` из источника показаны как `missing`, а у `storage`,
установленного без `organizations`, — два теста, которые установщик намеренно не
копирует; это нормально.

Пример: `install_kit_module privacy --source ../primarykit --dry-run` в проекте,
созданном с `--apps tasks`:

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

Или скопировать `apps/orders/` вручную: Django автоматически обнаружит его `manifest.py` и URLs при следующем запуске. Базовые Core/Users/Notifications должны уже быть. Команда не скачивает пакеты, не обновляет исходные папки, не выполняет миграции и не деплоит сервисы.

Перед копированием установщик проверяет каждый выбранный модуль так же, как генератор, и при любой ошибке не устанавливает ничего:

- каждый `manifest.py` статически проверяется `apps/core` **самого клиентского проекта**; манифест с полями, неизвестными вашему `apps/core`, отклоняется — сначала обновите `apps/core`;
- символические ссылки внутри выбранных папок модулей отклоняются и никогда не разыменовываются;
- `migrations/` копируется только у модулей с `migration_policy="bundled"` (bundled-модуль без файлов миграций отклоняется). У `client`-модулей исходные миграции пропускаются: выполните `makemigrations` и закоммитьте результат. Итоговое сообщение перечисляет, каким модулям нужен `makemigrations`, а какие поставляют свою историю;
- в `primarykit-origin.json`, если он есть, записывается политика миграций модуля, а коммит источника — только когда источник является чистым корнем Git и закоммиченные файлы совпадают со скопированными байтами. Изменённый или не-Git источник всё равно устанавливается, но без ссылки на коммит, поэтому последующие трёхсторонние обновления такого модуля требуют ручного ревью.

В клиентах, созданных из более старой версии, остаётся старый установщик: чтобы получить эти проверки, скопируйте вручную `apps/core/management/commands/install_kit_module.py` (и соответствующий `apps/core/doctor.py`).

**Особенности Catalog/Inventory:** в проекте есть `CATALOG_MODE` / `INVENTORY_MODE`. Прежде чем впервые добавить эти модули, убедитесь, что выбран верный `standalone` или `tenant` режим. После создания таблиц менять режим нельзя без отдельной миграции данных. Подробнее [ADR 0005](adr/0005-standalone-catalog-inventory.md).

## Типичные проблемы

- `relation ... does not exist`: не созданы или не применены миграции нового приложения.
- `Required module ... is missing`: нарушены обязательные зависимости `manifest.py`.
- Неверная схема Catalog/Inventory: пересмотрите MODE **до создания таблиц**, а на проде — спланируйте миграцию.
- API отвечает 401: отсутствует JWT / учётная запись не прошла правила верификации.
- Регистрация отвечает 403, `No installed app with label`, `ModuleNotFoundError: No module named 'django'`, занятый порт 5432, падающий клиентский CI: см. [частые проблемы](troubleshooting.md).
- API отвечает 404 на чужой объект: ожидаемое поведение защиты от IDOR.
- PostgreSQL не доступен: проверьте `docker compose ps` и `DATABASE_URL`.
- S3 не доступен: проверьте конфигурацию Storage отдельно, Statistics/Orders от S3 не зависят.

Продолжение: [частые проблемы](troubleshooting.md) · [каталог модулей](modules.md) · [пишем свой модуль](module-development.md) · [продакшен](deployment.md).
