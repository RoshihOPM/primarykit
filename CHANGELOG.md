# Changelog / История изменений

All notable PrimaryKit source changes are described here. Generated clients have independent release histories. See [maintainer playbook](docs/maintainer-playbook.md).

## [Unreleased]

### Added
- `scripts/module_upgrade.py --to REF`: refuses unless the source checkout is exactly that release — same commit and every file under `apps/` identical to it, including migrations and files hidden from `git status`. It never checks out, fetches or modifies the source. JSON output gains `requested_ref` and `resolved_commit`.
- `install_kit_module --dry-run` is now a full read-only plan (also `--json`): dependency closure in install order, files to be created, files that differ from or are missing in modules already present, declared settings, routes, migration policy and the follow-up command. The project is left byte-identical.

### Fixed
- `scripts/module_upgrade.py --apply-three-way` (and `--accept-reviewed`) crashed with `ModuleNotFoundError` when run from the command line as documented.

### Changed
- Python 3.15 is the default: CI, the Docker image, `.python-version` and the generated client CI template use it. `requires-python` is now `>=3.13,<3.16`; 3.13 keeps a CI job of its own. Existing generated clients are not changed.
- `v0.1.0-alpha.1` is published as a GitHub pre-release; its commit is now an upgrade baseline in `scripts/release_baselines.json` and in the `release-upgrades` CI matrix.

## [0.1.0-alpha.1] — 2026-12-28

First tagged prerelease (`v0.1.0-alpha.1`, Python package version `0.1.0a1`). Not production-certified; #88 and #89 remain open and are known limitations of this prerelease.

### Added
- Static project site in `site/` (EN/RU, no build step) and a `Project site` workflow that publishes it to GitHub Pages. The generator does not copy `site/` into clients.
- Reviewed acceptance for module upgrades (#89): `scripts/module_upgrade.py --apply-three-way --accept-reviewed MODULE... [--merged-path MODULE/PATH]... [--keep-client-migrations MODULE...]`. Contract files are still never written by the tool; a human places them in a client branch and the tool records the decision in `primarykit-origin.json`. Behaviour without the flags is unchanged.
- Migration history decision at acceptance (#88): a differing `bundled` history is refused unless the client keeps its applied history explicitly (`--keep-client-migrations` or an earlier `client` pin). `scripts/migration_adoption.py` reports `client_owned_history` for such a module.
- `scripts/release_baselines.json` and `scripts/ci_release_upgrade.py --baseline ID`: PostgreSQL upgrade scenario from three commit-pinned historical baselines, plus a `release-upgrades` CI matrix job. Scripted reviewer, six modules, no schema-changing upgrade; #88 and #89 remain open.
- Manifest `job_handlers`: modules declare their own background job handlers.

### Fixed
- Account throttles no longer trust client-supplied `X-Forwarded-For`. New `DJANGO_NUM_PROXIES` (default `0` = `REMOTE_ADDR` only) sets the trusted proxy hop count for both the local and the shared Redis throttle. **Deployments behind the example nginx must set `DJANGO_NUM_PROXIES=1`**, otherwise all anonymous callers share one bucket; throttle counters reset once on upgrade.
- Inbound webhooks: identical signed bytes are processed at most once even under a different, unauthenticated `X-Webhook-Delivery` id (two receipt rows per delivery, no migration). Non-ASCII signatures are rejected as invalid.
- `install_kit_module` now follows the generator's copy rules: validates manifests against the client's own `apps/core` before copying, refuses symlinks, copies only `bundled` migration histories, records a source ref only for committed bytes, and records `module_migration_policies`.
- Generated clients get a dedicated CI workflow (`scripts/templates/client-ci.yaml`) instead of a trimmed copy of the source workflow that could not pass; they no longer receive `README.ru.md` or dangling documentation links.
- PostgreSQL concurrency tests for standalone Inventory.
- Module upgrade apply modes verify source module bytes against the committed `HEAD` blobs: git-ignored or end-of-line-filtered files in the source checkout are refused instead of being copied and fingerprinted.

- Privacy: a second legal hold with a different reason is refused instead of overwriting the first; `release_legal_hold` now requires the matching `reason` and logs it. Releasing a hold re-queues only requests that were created for automatic execution; manual requests stay manual. `PRIVACY_AUTO_EXECUTION_ENABLED` must be a real boolean, public commands no longer accept `now=`, and manual execution records its actor. No schema change.
- Search returns only real full-text matches (it filtered on `rank > 0`, so multi-word, phrase and negated queries returned unrelated rows of the same scope). `scope_filters` rejects `None` values and keys containing `__`; NUL in the query text is rejected.
- Realtime: a dropped database connection no longer disables a worker until restart; server-side failures close with `1011` and are logged by exception type. New per-process caps `REALTIME_MAX_CONNECTIONS` (200), `REALTIME_MAX_CONNECTIONS_PER_USER` (5) and `REALTIME_DB_THREADS` (4); close codes `4429` and `4503`. An open socket closes after a password change.
- Users, Organizations, RBAC: profile, organization, branch and role updates lock the row and write only validated fields, so an overlapping PATCH can no longer undo a deactivation, a password change or a rename; role delete and role assignment no longer race.
- Workflows: `advance()` locks only the aggregate row (`of=("self",)`) and uses the write alias under a database router.
- CSV export neutralizes formulas after embedded `;`, tab or newline and behind Unicode whitespace or fullwidth characters; row-validator errors of more types are wrapped without chaining the cell value.
- HTTP integrations: stalled error bodies and TLS read errors go through `ProviderTransportError` and the retry rules; per-attempt read deadline; encoded dot segments and backslashes in paths are rejected; `ProviderResponse` repr no longer prints the body.
- Chat: a malformed attachment `message_id` returns 404 instead of 500. Usage quotas: `period_start=None` raises `QuotaRuleError`.
- Documentation: commands that failed as written, the quick start (superuser, login, first authenticated request), `DJANGO_NUM_PROXIES` in the operations pages, module catalogs re-derived from manifests (with a test), doctor codes, a troubleshooting page in both languages. Known limitation documented: production Compose and nginx examples do not serve Django admin static files.

### Changed
- Django 6.1.4 and sqlparse 0.6.1 (security fixes), pytest 9.2.0, ruff 0.17.5.

- Initial measured 75% aggregate commerce-test coverage gate (Orders, Sales, Payments), locked production dependency audit and focused Ruff security checks.
- Updated RU/EN project status and maintainer runbook with verified `main` ruleset and CI runs (2026-10-22); historical rights review remains open.
- MIT license, bilingual security, contribution and conduct policies.
- GitHub issue/PR templates, CODEOWNERS and weekly Dependabot configuration.
- Maintainer guidance for branch protection, full-history security review and prerelease gates.
- Generator guards against copying upstream maintainer identity/community templates into independent client repositories, while keeping MIT LICENSE.

### Notes
- Source project version is `0.1.0a1`. Everything listed above accumulated before the first tag; there is no earlier published release to upgrade from.
- `main` ruleset is active (GitHub configuration); repository vulnerability-reporting settings and full history/IP audit still need independent verification.

## [Не выпущено]

- `scripts/module_upgrade.py --to REF`: отказ, если исходники кита не совпадают с указанным релизом — тот же коммит и все файлы в `apps/`, включая миграции и файлы, скрытые от `git status`. Исходники не переключаются, не скачиваются и не меняются. В JSON добавлены `requested_ref` и `resolved_commit`.
- `install_kit_module --dry-run` теперь полноценный план без записи (также `--json`): зависимости в порядке установки, создаваемые файлы, расхождения и недостающие файлы в уже установленных модулях, настройки, маршруты, политика миграций и следующая команда.
- Исправлено: `scripts/module_upgrade.py --apply-three-way` падал с `ModuleNotFoundError` при запуске из командной строки.
- Python 3.15 используется по умолчанию: CI, Docker-образ, `.python-version` и шаблон CI для клиентов. `requires-python` теперь `>=3.13,<3.16`; для 3.13 в CI осталось отдельное задание. Уже сгенерированные клиенты не меняются.
- `v0.1.0-alpha.1` опубликован как пре-релиз на GitHub; его коммит добавлен в базовые версии (`scripts/release_baselines.json`) и в матрицу CI `release-upgrades`.

## [0.1.0-alpha.1] — 28.12.2026

Первый пре-релиз с тегом (`v0.1.0-alpha.1`, версия пакета `0.1.0a1`). Не сертифицирован для production; #88 и #89 открыты и являются известными ограничениями.

- Статический сайт проекта в `site/` (EN/RU, без сборки) и workflow `Project site` для публикации на GitHub Pages. Генератор не копирует `site/` в клиентские проекты.
- Принятие проверенных контрактных изменений при обновлении модулей (#89): `--apply-three-way --accept-reviewed`, `--merged-path`, `--keep-client-migrations`. Контрактные файлы инструмент по-прежнему не записывает; без флагов поведение прежнее.
- Решение об истории миграций при принятии (#88); статус `client_owned_history` в `scripts/migration_adoption.py`.
- `scripts/release_baselines.json` и `scripts/ci_release_upgrade.py`: сценарий обновления PostgreSQL-клиентов от трёх исторических коммитов и CI-задание `release-upgrades`. «Ревьюер» — скрипт, шесть модулей, обновлений с изменением схемы нет; #88 и #89 остаются открытыми.
- Поле manifest `job_handlers`: модуль сам объявляет обработчики фоновых заданий.
- Исправлено: режимы применения обновлений сверяют байты исходных модулей с закоммиченными объектами `HEAD`; игнорируемые Git файлы и файлы с изменёнными переводами строк отклоняются.
- Исправлено: лимиты аккаунта не доверяют клиентскому `X-Forwarded-For`; число доверенных прокси задаётся `DJANGO_NUM_PROXIES` (по умолчанию `0`). **За nginx из примера нужно `DJANGO_NUM_PROXIES=1`.**
- Исправлено: входящие вебхуки обрабатывают одинаковые подписанные байты не более одного раза, даже с другим `X-Webhook-Delivery`.
- Исправлено: `install_kit_module` следует правилам генератора (проверка манифестов ядром клиента, отказ от symlink, только `bundled`-миграции, `module_migration_policies`).
- Исправлено: сгенерированные клиенты получают собственный CI-workflow вместо урезанной копии исходного; добавлены PostgreSQL-тесты конкурентности standalone Inventory.
- Исправлено (privacy): второй запрет с другой причиной отклоняется, а не затирает первый; `release_legal_hold` требует совпадающую причину и пишет её в журнал. После снятия запрета в очередь возвращаются только заявки, созданные для автоисполнения. `PRIVACY_AUTO_EXECUTION_ENABLED` должен быть настоящим булевым значением. Схема не менялась.
- Исправлено (search): возвращаются только настоящие полнотекстовые совпадения; `scope_filters` отклоняет `None` и ключи с `__`.
- Исправлено (realtime): обрыв соединения с БД больше не выводит воркер из строя; серверные сбои закрывают сокет кодом `1011`. Новые лимиты `REALTIME_MAX_CONNECTIONS` (200), `REALTIME_MAX_CONNECTIONS_PER_USER` (5), `REALTIME_DB_THREADS` (4), коды `4429` и `4503`. Открытый сокет закрывается после смены пароля.
- Исправлено (users, organizations, rbac): обновления блокируют строку и пишут только проверенные поля, поэтому пересекающийся PATCH не откатывает блокировку пользователя, смену пароля или переименование; удаление и назначение роли больше не конфликтуют.
- Исправлено: `workflows.advance()` блокирует только свою строку; CSV-экспорт обезвреживает формулы после разделителей; HTTP-интеграции корректно обрабатывают зависшие ответы и ошибки TLS; некорректный `message_id` вложения чата даёт 404.
- Документация: исправлены нерабочие команды, быстрый старт доведён до входа в систему, `DJANGO_NUM_PROXIES` добавлен в страницы по эксплуатации, каталоги модулей сверены с манифестами, добавлена страница с типовыми проблемами. Известное ограничение: примеры Compose и nginx не отдают статику админки Django.
- Django 6.1.4 и sqlparse 0.6.1 (исправления безопасности), pytest 9.2.0, ruff 0.17.5.
- Лицензия MIT, двуязычные SECURITY/CONTRIBUTING/Code of Conduct.
- GitHub-шаблоны, CODEOWNERS и Dependabot.
- Инструкция по защите main и аудиту Git-истории.
- Сгенерированные проекты получают текст MIT, но не настройки владельца исходной репы.

Релизы сгенерированных клиентов, их миграции и безопасность развёртывания остаются отдельной ответственностью.
