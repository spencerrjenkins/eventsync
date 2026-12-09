# ADR 1: Use the LiveWhale JSON API

**Status:** accepted

**Context.** The site exposes HTML, JSON, iCal and RSS. The iCal feed lacks categories, is subject
to the same default truncation, and contains malformed RRULEs.

**Decision.** JSON only, fetched by explicit date slices. Each occurrence of a repeating series is
its own row, so recurrence rules are not needed.

**Consequences.** Structured data with facets for filtering, in about 13 requests per poll. HTML
scraping is avoided entirely. Repeating series become individual calendar entries. Date slicing is needed to work around truncation and
`end_date` behavior (DESIGN §2).
