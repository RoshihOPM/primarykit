# Offline Project Doctor

Этот инструмент расположен внутри копируемого `apps/core/doctor.py`. Он запускается после создания отдельного Django backend без исходного репозитория PrimaryKit, без настройки Django и без доступа к БД.

```bash
uv run python -m apps.core.doctor
uv run python -m apps.core.doctor --strict
uv run python -m apps.core.doctor --json
uv run python -m apps.core.doctor --root /path/to/client
```

**Exit code:** 0 — ошибок нет (с `--strict` также нет предупреждений); 1 — найдена проблема.

## Что проверяется

| Код | Тип | Причина |
| --- | --- | --- |
| `apps_missing` | error | Нет каталога `apps/` (проверка на этом останавливается) |
| `baseline_missing` | error | Отсутствует базовый модуль `core`, `users` или `notifications` |
| `module_structure` | error | В папке модуля нет `__init__.py` / `apps.py` или имя папки недопустимо |
| `invalid_manifest` | error | `manifest.py` не проходит статическую проверку контракта |
| `dependency_missing` | error | Обязательная зависимость из `requires` не установлена |
| `dependency_cycle` | error | Цикл в обязательных зависимостях |
| `settings_missing` | error | Нет `config/settings/base.py` |
| `schema_mode_unknown` | warning | `CATALOG_MODE` / `INVENTORY_MODE` нельзя статически определить |
| `tenant_dependency_missing` | error | Tenant-режим требует Organizations (для Inventory также Catalog) |
| `pyproject_missing`, `invalid_pyproject` | error | `pyproject.toml` отсутствует или не читается |
| `kit_dependency` | error | В зависимостях `pyproject.toml` указан пакет `primarykit` |
| `lock_missing` | error | Нет `uv.lock` — сборка невоспроизводима |
| `invalid_lock` | error | `uv.lock` не читается как TOML |
| `lock_root_mismatch` | error | Имя/версия виртуального корневого пакета в `uv.lock` не совпадают с `pyproject.toml` |
| `kit_import` | error | Код в `apps/` или `config/` импортирует `primarykit` или `scripts.new_project` |
| `origin_invalid` | warning | `primarykit-origin.json` не читается или `included_apps` некорректен |
| `origin_stale` | warning | Список модулей в `primarykit-origin.json` не совпадает с установленными |
| `schema_modes_invalid` | error | `schema_modes` в `primarykit-origin.json` — не словарь или содержит недопустимый модуль/режим |
| `schema_mode_changed` | error | Режим Catalog/Inventory в настройках отличается от зафиксированного в `primarykit-origin.json` |

Последние четыре кода проверяются только при наличии `primarykit-origin.json`. С `--strict` предупреждения тоже дают exit code 1.

Проверяются **только статические исходники**, никаких импортов бизнес-модулей, выполнения manifest, сетевых вызовов или автоматических исправлений. Каталог source kits можно проверить тем же способом.

## Что не проверяется

Отсутствие коллизий внутри Django URL patterns, реальное состояние миграций, доступность и схема БД, безопасность API, корректность функционала, разброс версий третьесторонних пакетов, TLS, внешние очереди и S3. Для этого нужны Django checks, миграционные тесты, PostgreSQL CI, review и production checklist.

Изменения бизнес-логики принадлежат клиентскому проекту; `doctor` не скачивает и не обновляет модули.
