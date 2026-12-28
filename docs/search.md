# Portable PostgreSQL Search

`apps/search` is an optional, stateless source module: no new table, migrations, global API, Elasticsearch or runtime dependency on PrimaryKit.

## Application contract

Call `search_queryset(authorized_queryset, scope_filters={"organization_id": verified_org_id}, text=term, fields=("name", "description"), limit=25)`. The **authorized_queryset** must already enforce membership/permissions. `scope_filters` must be nonempty **and derived from server-verified context**, not from HTTP request parameters. Both filters are applied together. Scope keys must be plain field names and values must not be `None`: a key containing `__` (lookup or relation traversal) or a `None` value (which the ORM would turn into `IS NULL`) raises `ValueError`. Because of that, **personal rows (`organization_id IS NULL`) cannot be selected through `scope_filters`**: `{"organization_id": None}` and `{"organization__isnull": True}` are both rejected. Scope them in the authorized queryset and pass the verified owner as the scope, for example `search_queryset(Note.objects.filter(organization__isnull=True), scope_filters={"owner_id": request.user.pk}, ...)`. Never drop the `IS NULL` condition: a scope of only `owner_id` would also return that user's rows inside every organization. This helper cannot prove that an arbitrary user-supplied organization ID is authorized: the endpoint and service must validate that independently.

Only local CharField/TextField columns are allowed, not relationship traversals; no client-supplied ORM lookups, field lists, unbounded offsets or sort expression. Query terms are capped at 200 characters and must not contain NUL, fields at eight, results at 100. Queries use PostgreSQL `websearch_to_tsquery` with `simple` config. Rows are selected by a real full-text match (`tsvector @@ tsquery`); `ts_rank` only orders the matched rows. Unquoted words are ANDed, `"quoted text"` is a phrase, `or` is alternation and `-word` excludes rows. A query with only exclusions (`-word`) returns every other row of the scope, up to `limit`; a query with no searchable terms returns nothing. There is no SQLite fallback, except for fast input-validation tests; PostgreSQL integration tests are mandatory.

## Operations and trade-offs

The current implementation computes a vector at query time. It is suitable for **modest owner/tenant partitions**, not global millions-of-row catalogues. Measure `EXPLAIN (ANALYZE, BUFFERS)` on staging with realistic cardinality. For growing datasets, add **client-owned** expression or generated `tsvector` + GIN indexes matching the actual query and FTS configuration. Always index the owner/organization scoping keys too.

No generic search route is registered. Clients add their own authorization, rate limiting, response schema and query budgets. Never use search as an access-control check.
