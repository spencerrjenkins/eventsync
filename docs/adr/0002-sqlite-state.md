# ADR 2: SQLite for state

**Status:** accepted

**Context.** State must survive crashes between any two API calls, and the first sync runs about
1,500 writes.

**Alternatives.** A JSON file rewrites everything per event and needs hand-rolled atomicity. A
server database is absurd for a personal tool. Using only Google's `extendedProperties` as state
requires listing the calendar every cycle and cannot record failures or deletions.

**Decision.** SQLite in WAL mode, behind the `StateStore` port, with numbered migrations.

**Consequences.** Atomic per-action commits and stdlib-only code. The database is one file that
is easy to inspect and easy to lose, but deterministic IDs make loss recoverable (ADR 3).
