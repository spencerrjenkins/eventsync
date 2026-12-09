# ADR 3: Deterministic Google event IDs

**Status:** accepted

**Context.** Local commit and remote insert cannot be atomic. With server-generated IDs, a crash or
a timed-out request whose insert succeeded creates a duplicate on retry.

**Decision.** Derive `id = uuid5(namespace, "{source}:{key}").hex`. Treat 409 as "already exists,
adopt it".

**Consequences.** Inserts are idempotent, and state can be rebuilt from an existing calendar.
Deleted events keep their ID as a tombstone, so re-creation must go through `RESTORE` (a patch
setting `status: confirmed`), and adoption must check for `cancelled`. The namespace is permanent:
changing it would orphan every existing event.
