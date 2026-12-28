# Kanban (opt-in)

**Language:** English · [CRM starter (EN)](crm-starter.md) · [Русский: CRM Starter](../crm-starter.md) · [Docs index](README.md)

Select `--apps kanban` (or `--preset crm`). The module is an owner-private board
with a small authenticated REST API under `/api/v1/kanban/`. It is **not** a
ready-made CRM, a workflow engine or a drag-and-drop frontend.

## Data model

- `Board` is owned by one user. `Column` belongs to one board and has a dense `position`.
- `Card` belongs to one board and one column and has `title`, `description`,
  `position` and an optimistic `version`.
- `CardMove` records every move between two columns (card, actor, from/to column, version).

## REST API

All endpoints require JWT authentication (`Authorization: Bearer …`) and return
only rows of boards owned by the caller; another user's board, column or card
answers 404. There is **no DELETE** and no PUT: the allowed methods are
GET, POST and PATCH.

| Endpoint | Methods | Notes |
| --- | --- | --- |
| `/api/v1/kanban/boards/` , `/boards/{id}/` | GET, POST, PATCH | Fields: `id`, `name`, `created_at` |
| `/api/v1/kanban/columns/`, `/columns/{id}/` | GET, POST, PATCH | Fields: `id`, `board`, `name`, `position` (read-only). PATCH renames; changing `board` is rejected with 400 |
| `/api/v1/kanban/columns/{id}/reorder/` | POST | Body: `expected_position`, `position`. A stale `expected_position` answers 409 |
| `/api/v1/kanban/cards/`, `/cards/{id}/` | GET, POST, PATCH | Fields: `id`, `board`, `column`, `title`, `description`, `position`, `version` (the last two read-only). The column must belong to the board |
| `/api/v1/kanban/cards/{id}/move/` | POST | Body: `target_column_id`, `expected_version`, optional `position` |

Editing a card (`PATCH /cards/{id}/`) requires `expected_version` and accepts
only `title` and `description`; to change the column use `move`. A stale
`expected_version` on edit or move answers **409** (`Card has changed; refresh and retry.`).
A `target_column_id` from another board answers 400.

## Service rules

- `move_card(actor, card_id, target_column_id, expected_version, position=None)`
  locks the board row, checks ownership and the version, and renumbers the
  affected columns as dense positions in one transaction. Every card whose
  position or column changes gets `version + 1`, so clients must re-read
  neighbouring cards after a move. Without `position` the card goes to the end
  of the target column; moving within the same column without `position` is a no-op.
- `create_card`, `create_column`, `rename_column`, `reorder_column` and
  `edit_card` are the only supported writers. Custom client code must call them
  and must not write Kanban rows through unscoped ORM calls: ordering and
  version invariants live in the services, not in database constraints.
- The signals `before_card_move` and `before_column_rename` let an integration
  veto an operation. The optional `crm_pipeline` module uses them to protect
  boards that project Deals; see the [CRM starter](crm-starter.md).

## Migrations

`kanban` has `migration_policy="client"`: run
`uv run python manage.py makemigrations kanban`, then `migrate`, and commit the
generated migrations in the client repository.

## Out of scope

Multi-user board ACL, tenant (organization) scoping, deletion endpoints,
invitations, move-history retention and a frontend are not provided. Leads and
Deals own their own statuses; Kanban does not synchronize with them unless you
install `crm_pipeline` or write an explicit client adapter.
