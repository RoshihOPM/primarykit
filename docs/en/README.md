# PrimaryKit documentation (English)

**Language:** English · [Русский](../README.md) · [Project home](../../README.md)

This is the English-language guide to the **implemented source catalog**, verified against the repository's `main` branch on 2026-10-18. The source version is `0.1.0`; a successful CI run is not a certification of an arbitrary generated client's production configuration.

## Read in order

1. [Quick start and migrations](getting-started.md) · [Troubleshooting](troubleshooting.md)
2. [Module catalog, dependencies and URLs](modules.md)
3. [Architecture, ownership and compatibility](architecture.md)
4. [Implemented capabilities and feature limits](features.md)
5. [Operations and security checklist](operations.md)
6. [Project status and release readiness](project-status.md)

## Newly implemented module guides (#45–#52)

[Shared tenant permissions](tenant-permissions.md) · [Workflows](workflows.md) · [Tasks scheduler](tasks-scheduler.md) · [Device sessions](device-sessions.md) · [Usage quotas](usage-quotas.md) · [Chat / Realtime](chat-realtime.md) · [Privacy retention](privacy-retention.md) · [Module scaffold](module-scaffold.md)

## More English guides

| Area | Guides |
| --- | --- |
| CLI and frontend SDK | [CLI and TypeScript SDK](cli-typescript-sdk.md) |
| Upgrading copied modules | Start with [Updating copied modules safely](module-updates.md), then the [three-way upgrade plan](three-way-upgrade-plan.md) |
| Migrations | [Migration lifecycle](migration-lifecycle.md), [bundled migration contract](bundled-migration-contract.md), [Catalog/Inventory schema profiles](schema-migration-compatibility.md) |
| CRM and classifieds | [CRM starter](crm-starter.md), [Kanban](kanban.md), [Favorites and saved searches](favorites.md) |
| Quality | [PostgreSQL CI for generated clients](ci-quality.md) |

## Reference documentation by topic

The following detailed documents are in the source-level `docs/` directory; some are in Russian, some in English. The English guides above describe the same current features.

| Area | Detailed source reference |
| --- | --- |
| Generator, CLI, onboarding | [Project generator](../project-generator.md), [module scaffold](../module-scaffold.md), [updating copied modules](module-updates.md) (start here for upgrades; the [upgrade report reference](../module-upgrades.md) and the [upgrade safety contract](../module-upgrade-safety-contract.md) have the details), [project doctor](../doctor.md), [OpenAPI compatibility](../api-compatibility.md) |
| Independent clients | [Independent projects](../independent-projects.md), [manifest compatibility](../module-compatibility.md), [module development](../module-development.md), [optional code-quality tools](../code-quality-tools.md) |
| Authentication / tenants | [Users](../users-architecture.md), [sessions](../device-sessions.md), [Organizations](../organizations-architecture.md), [RBAC](../rbac-architecture.md), [API keys](../api-keys.md) |
| Business contexts | [Catalog](../catalog-architecture.md), [Inventory](../inventory-architecture.md), [commerce](../commerce-architecture.md), [Storage](../storage-architecture.md), [Statistics](../statistics-architecture.md) |
| Async / integration | [Tasks and scheduling](../tasks-architecture.md), [Outbox](../outbox-architecture.md), [webhooks](../webhooks.md), [Celery](../celery-rabbitmq.md), [Chat / realtime](../chat-realtime.md) |
| Policies and utilities | [Workflows](../workflows.md), [usage quotas](../usage-quotas.md), [privacy](../privacy-retention.md), [idempotency](../idempotency.md), [CSV](../csv-exchange.md), [search](../search.md) |
| Runtime / operations | [Deployment](../deployment.md), [production operations](../production-operations.md), [Redis](../redis-cache.md), [rate limits](../rate-limiting.md), [observability](../observability.md), [HTTP integrations](../http-integrations.md), [feature flags](../feature-flags.md) |

Architecture decisions: [0001](../adr/0001-copy-based-modular-monolith.md), [0002](../adr/0002-storage-bounded-context-and-policies.md), [0003](../adr/0003-implemented-ddd-boundaries.md), [0004](../adr/0004-copyable-module-contract.md), [0005](../adr/0005-standalone-catalog-inventory.md).

See also [Security Policy](../../SECURITY.md), [Contributing](../../CONTRIBUTING.md), [Code of Conduct](../../CODE_OF_CONDUCT.md), and [maintainer playbook](../maintainer-playbook.md).

## Documentation scope

Core onboarding, architecture, module coverage, production boundaries and release status are documented in **both languages**. Deep per-module references have not all been independently translated into English; do not assume the English index is a complete line-by-line translation. Code, tests and manifests are authoritative when documentation and implementation diverge.

- [AI-assisted development](../ai-assisted-development.md) — offline agent context, boundaries and handoff recipe.

- [Classified listings](../listings.md) — seller-authored advertisements, separate from SKU Catalog.
