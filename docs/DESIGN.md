# eventsync: design

**Status:** implemented as v0.1. **Evidence gathered:** 2026-12-09, against the live site.

## 1. Goal

A background program on the user's Mac that polls events.berkeley.edu at configured intervals,
remembers what it has already handled, and adds anything new to Google Calendar through the
Google Calendar API. New websites must be addable without touching the sync core.

### Requirements

| # | Requirement | Where it is met |
|---|---|---|
| R1 | Runs unattended in the background | `eventsync run` under a launchd agent (§8) |
| R2 | Polls at specified intervals | Per-source `interval`, wall-clock scheduler (§8) |
| R3 | Keeps durable state of what was added | SQLite state store (§6) |
| R4 | Adds only what is not yet added | Pure planner (§5), deterministic IDs (§7) |
| R5 | Uses the Google Calendar API | `GoogleCalendarSink` (§7) |
| R6 | New websites are easy to add | `EventSource` port, entry-point registry ([guide](adding-a-source.md)) |
| R7 | Professional quality at every level | Typed, layered, tested, documented (§10) |

### Non-goals

- Two-way sync. Edits made in Google Calendar are never read back into the source.
- Multi-user or hosted operation. This is a single-user program on a personal machine.
- Windows and Linux service management. The core is portable, but only launchd is implemented.

## 2. What the site actually does

The site runs on LiveWhale, a CMS with public JSON and iCal feeds, and `robots.txt` does not
restrict them. Scraping HTML would be strictly worse. Probing the feeds produced findings that
contradict the obvious implementation, and each one drives a design decision:

| # | Observation | Consequence |
|---|---|---|
| F1 | **Some URLs serve badly stale copies.** `/live/json/events/max/5` returned data from Nov 9 or Nov 29 on Dec 9, depending on the request. `/hide_repeats/true` returned September. `Cache-Control: no-cache` does not bypass this. | Inspect `X-Smart-Cache`/`Last-Modified` on every response. If stale, retry once with a cache-busting query. If still stale, discard that page and mark the snapshot incomplete, since old data could overwrite newer calendar entries. |
| F2 | **The default query is silently truncated.** It returns about 1,000 events and stops about six months out (1,550 rows), while slicing by month finds 2,158+ rows reaching 2029. | Query explicit date windows, and bisect any slice that approaches the cap. |
| F3 | **`end_date` is not a clean bound.** `12-31..12-31` returned 4 rows and `12-31..01-01` returned 19 for the same date. | Overlap adjacent slices and dedupe on `(id, date_ts)`. |
| F4 | **Multi-day events expand to one row per remaining day.** One exhibit has 183 rows, and the rows shrink daily as days pass. `repeats_start`/`repeats_end` hold the true span (verified on all 56 all-day and 910 timed non-series events). | Coalesce by event ID into one calendar event spanning the true dates. Otherwise a single exhibit would become 183 calendar entries. |
| F5 | **Each occurrence of a repeating series is its own row with its own ID**, for example 334317 to 334321 for five dates of one exhibit. Rows match the RRULE expansion, with excluded dates already absent. | One row is one occurrence. No recurrence handling at all, and a single canceled occurrence just works. |
| F6 | **iCal RRULEs are unreliable:** some are invalid (`BYDAY=-51TU`) and `DTSTART` rolls forward. | Another reason not to use iCal. |
| F7 | **Field types and encoding are loose.** `is_all_day` is `1`, `None` or `False`. Titles and URLs contain HTML entities. Locations contain `<br/>`. `event_types` contains the literal `"NULL"`. | Lenient wire schema, with normalization isolated in one mapper. |
| F8 | **163 timed events have no end time**, and Google requires one. | Configurable default duration (1 hour), stated in the event description. |
| F9 | **Cross-posted duplicates exist:** 156 groups share a title and start time, 85 of them also share a location. | Collapse only when title, start and location all match, so Rec Sports courts stay separate. Remember each suppressed copy (`duplicate` state), because copies get edited at different moments and would otherwise split apart. |
| F10 | **Past events leave the feed**, and `If-None-Match` returned 200. | Absence only means "removed" for future events. Conditional requests offer nothing. |
| F11 | **Scale:** roughly 1,550 distinct events in a 12-month horizon. | Throttled writes, resumable cycles, soonest-first ordering, and a dedicated calendar. |

Google's documented constraints:

- 600 requests per minute per user, and "operational limits might be triggered" by writing to one
  calendar in quick succession. Rate errors surface as 403 or 429.
- Client-supplied event IDs use base32hex and must be unique per calendar.
- A project in **Testing** status gets refresh tokens that **expire after 7 days**, which would
  silently kill a background program. The setup guide requires publishing the project to
  production status.
- `calendar.app.created` allows creating secondary calendars and managing their events, without
  access to anything else.

> **Correction during implementation.** The first draft of F5 said series expose only their next
> occurrence, based on checking three IDs on one date. It led to an iCal-based recurrence design.
> A dry-run audit showed the mapped output containing duplicate series, which disproved the claim
> (each occurrence has its own ID), and that whole subsystem was removed. The same dry run found
> `cost` arriving as an integer, which is why `eventsync sync --dry-run` is the first thing to try
> against any new source.
>
> **Independent review.** A fresh reviewer then found ten defects that the passing test suite had
> missed, including cross-posts splitting permanently and a lost calendar being read as mass user
> deletion. Each was reproduced, given a regression test, and fixed; the design below reflects the
> results.

## 3. Architecture

Hexagonal: a pure core, with every external system behind a port.

```mermaid
flowchart LR
  subgraph adapters_in[Source adapters]
    LW[LiveWhale]
    FUTURE[future sites]
  end
  subgraph core[Core]
    SVC[SyncService]
    PLAN[planner: pure]
    SVC --> PLAN
  end
  subgraph adapters_out[Other adapters]
    G[Google Calendar sink]
    DB[(SQLite state)]
    N[Notifier]
  end
  SCHED[Daemon scheduler] --> SVC
  CLI --> SVC
  CLI --> SCHED
  LW -->|SourceSnapshot| SVC
  FUTURE -.-> SVC
  SVC --> G
  SVC --> DB
  SCHED --> N
```

Dependency rule: `domain` imports nothing from the project. `sync` imports only `domain` and the
ports. Adapters import `domain`. Only `app.py` (the composition root) knows concrete classes. An
import-boundary test enforces this.

```
src/eventsync/
  domain/      Event, schedules, snapshots, fingerprints, errors, ports
  sync/        planner.py (pure), filters.py (pure), service.py (executes plans)
  sources/     registry.py, livewhale/{api,schema,mapper,plugin}.py
  sinks/google/  auth.py, mapper.py, sink.py
  state/       sqlite.py + numbered migrations
  daemon/      scheduler.py, lock.py, launchd.py, runner.py, runtime.py (files shared with the app)
  support/     http.py, retry.py, text.py, notify.py, logging.py, clock.py
  control/     What the desktop app does, with no toolkit: settings editing, status, problems,
               diagnostics, filter preview. See GUI-DESIGN.md.
  gui/         The desktop app: widgets only, optional extra, and nothing else may import it.
  config.py  app.py  cli.py
```

## 4. Domain model

`Event` is immutable and source-agnostic: `source`, `key`, `title`, `schedule`, `description`
(plain text), `location`, `url`, `canceled`, `facets` (`{"group": {...}, "tag": {...}}`, used by
filters).

`schedule` is `AllDay(start, end_exclusive)` or `Timed(start, end, timezone)`, so an invalid
combination cannot be represented.

**Event identity** must survive edits, so the key is the site's event ID rather than anything
derived from the date. A time change then becomes an update, not delete+create.

**Fingerprint:** SHA-256 of the canonical JSON of user-visible fields, with a version prefix.
Change detection uses this rather than `last_modified`, which does not cover every visible
change and is not available from every future source.

## 5. Sync algorithm

`plan(snapshot, records, policy, now) -> list[Action]` is pure, so it can be exhaustively tested.

| Local record | Event in snapshot? | Action |
|---|---|---|
| any | yes, already over | nothing |
| none, `pending`, or promoted `duplicate` | yes, passes filters | `CREATE` (unless retries are exhausted for this fingerprint) |
| none, `pending`, or promoted `duplicate` | yes, filtered out | nothing |
| `duplicate`, original still present | yes | nothing |
| `synced`, same fingerprint | yes | nothing |
| `synced`, new fingerprint | yes | `UPDATE` |
| `removed` | yes | `RESTORE` |
| `user_deleted` | yes | nothing, ever |
| `synced`, future | no, snapshot complete | `DELETE` if `on_removed = "delete"` |
| `synced`, past | no | nothing (F10) |

Rules that matter:

- **Filters apply only to creation.** Narrowing a filter never deletes anything already added.
- **User deletions are final.** A record becomes `user_deleted` when the remote event is found to
  be deleted, and the program will not resurrect it. Every remote write that could revive an event
  (update, delete) checks first. A 404 is only believed once the calendar itself is confirmed to
  exist, so losing a calendar never reads as the user deleting everything.
- **Past events are left alone.** Anything already over is neither added nor rewritten. The window
  looks back 7 days so an overnight event in progress keeps its true first row (F4).
- **Removal needs proof.** Deletes require a complete snapshot and are blocked entirely if they
  would exceed `max_removal_fraction` (default 20%), so a site glitch cannot wipe the calendar.
  Absence only counts within the covered window, so lowering `horizon_days` deletes nothing.
  Default `on_removed = "keep"`: the request was to add events, so deletion is opt-in.
  Canceled events stay on the calendar with a `CANCELED:` title rather than disappearing.
- **Ordering:** deletes, then updates, then creates soonest-first, so hitting a quota leaves the
  most useful events on the calendar.

**Execution** applies one action at a time and commits to SQLite after each:

| Failure | Response |
|---|---|
| Event rejected (400) | Record the failure and continue. Skip after `max_attempts` until the event changes. |
| Rate limit or quota, after retries | Stop the cycle cleanly. The remainder is still pending next cycle. |
| Auth failure | Abort, and notify the user once. |
| Source failure | No writes for that source. Other sources are unaffected. |

## 6. State

SQLite (WAL, `PRAGMA user_version` migrations). It gives per-action atomic commits, needs no
server, and can be inspected with standard tools. See [ADR 2](adr/0002-sqlite-state.md).

- `events(source, key, remote_id, calendar_id, fingerprint, state, starts_at, ends_at, first_seen,
  last_seen, last_synced, failure_count, failed_fingerprint, last_error, title, location, url)`.
  The last three, added in schema 3, exist only so the app can show the event. Nothing decides
  anything from them.
- `sources(source, calendar_id, last_attempt, last_success, last_error, ...)`
- `runs(id, source, started_at, finished_at, outcome, created, updated, deleted, failed, ...)`

## 7. Google Calendar

**Deterministic event IDs** are the keystone of crash safety: `uuid5(ns, "{source}:{key}").hex`,
which is valid base32hex. If the process dies between Google's insert and the SQLite commit, the
retried insert gets a 409, and the program adopts the existing event rather than duplicating it.
See [ADR 3](adr/0003-deterministic-event-ids.md).

**Dedicated calendar by default.** 1,500+ events would make a primary calendar unusable, while a
secondary calendar can be toggled off with one click and needs only the narrow
`calendar.app.created` scope. Setting `calendar_id` targets an existing calendar and switches to
`calendar.events.owned`. Scopes are derived from config.

**Protecting the user's calendar.** Every event is written with:

- `transparency: transparent`, so it does not mark the user busy.
- `reminders: {useDefault: false}`, so it does not generate thousands of notifications.
- No attendees, so nobody is ever emailed.

Updates use `patch` on managed fields only, preserving colors or reminders the user set. Each
update first does a `get`, because a deleted event still exists as a `cancelled` tombstone and
patching it could resurrect it.

**Rate:** one write at a time, throttled to 2 per second by default. The first sync takes roughly
15 minutes and is resumable. The batch API is not used, because batched calls count individually
against quota and it complicates per-event error handling, for no benefit in a background job.

**Tokens:** stored at mode `0600` in the application support directory. See
[ADR 4](adr/0004-file-token-store.md).

## 8. Daemon

A long-running `eventsync run` under a launchd agent with `RunAtLoad` and `KeepAlive`, rather than
launchd's `StartInterval`, because this allows per-source intervals, in-process backoff and a
single place for failure state. See [ADR 5](adr/0005-long-running-daemon.md).

- **Laptop sleep:** sleeps in ticks of at most 30 seconds and compares wall-clock time, so a
  machine waking after 8 hours syncs immediately rather than waiting out a paused timer.
- **Restarts:** the next due time derives from the persisted `last_success`, so restarting does
  not re-poll.
- **Jitter:** ±10% of the interval. **Failure backoff:** exponential, capped at the interval.
- **Fatal config or auth errors do not exit.** Exiting under `KeepAlive` causes a crash loop and a
  notification every minute. The daemon stays up, notifies once on the healthy-to-failing
  transition, and retries. An invalid config at startup is waited out the same way.
- **Single instance:** an `flock` on a lock file, shared with manual `eventsync sync`.
- **Shutdown:** SIGTERM finishes the current action, then stops.
- **Settings:** each tick checks whether `config.toml` changed. A valid change rebuilds the jobs with
  no restart. An invalid one is reported once and the current settings keep running.
- **Pause and stop:** read from `control.json` each tick, and before each write during a sync
  ([ADR 7](adr/0007-file-based-agent-control.md)). A sync interrupted by a pause is due again the
  moment it resumes, rather than waiting for the hourly retry of an unfinished sync.
- **A sync from the app:** a success newer than any the job has seen postpones the next scheduled
  run. Older ones don't count, or they would cancel the retry after a failure.

**Observability:** rotating `key=value` logs, a `runs` table, `eventsync status` and a macOS
notification on failure transitions. A background job that fails silently is the main operational
risk, so `status` reports the time of last success.

## 9. Politeness toward the site

Identifying User-Agent, one request per second, default 6-hour interval, a 15-minute minimum
enforced by config validation, retries that honor `Retry-After`, and only the response fields
needed. A full poll is about 13 requests.

## 10. Quality strategy

| Layer | What it proves | Tools |
|---|---|---|
| Unit | Mappers, planner tables, retry, scheduler with a fake clock | pytest |
| Property | Convergence: applying a plan then re-planning yields nothing; ID invariants | hypothesis |
| Fixture | Mapper behavior on real captured feed rows (scrubbed) | pytest |
| Contract | Any `EventSource` meets the port's rules, reusable by future adapters | `tests/contract` |
| Integration | Real `googleapiclient` against an in-process fake Calendar server, with real SQLite: crash recovery, state loss, quota stops, user deletion | pytest |
| CLI | Commands, exit codes, dry run | Typer test runner |
| App behavior | Real widgets driven by pytest-qt, with the real engine, SQLite and config files | `tests/gui`, `tests/control` |
| App with agent | A real agent process, controlled only through the shared files: pause, stop, reload, kill | `tests/integration/test_app_and_agent.py` |
| Design rules | Every screen, both appearances: clipping, keyboard reach, accessible names, contrast | `tests/gui/test_design.py` |
| Native (opt-in) | Starts on the real macOS windowing system, off screen | `pytest -m native` |
| Live (opt-in) | The real feed still matches the schema | `pytest -m live` |

Static: `mypy --strict`, ruff lint and format. CI runs all of it on GitHub Actions.

**Not automatically tested:** real Google OAuth and real API writes, which need the user's
credentials, and how the app looks in the real menu bar, which would need screen access.
`eventsync doctor` and the setup guide cover the first of these.

## 11. Failure modes

| Scenario | Outcome |
|---|---|
| Crash after insert, before commit | Next run: 409, adopt. No duplicate. |
| State DB lost, `calendar_id` configured | All inserts 409, adopted. State rebuilt, no duplicates. |
| State DB lost, managed calendar | A new calendar would be created. Recovery: set `calendar_id` to the old calendar ([runbook](operations.md)). |
| User deletes an event | Detected on next update or adoption. Never re-added. |
| User deletes the calendar, or loses access | Clear error, no re-creation, and no event is written off. `eventsync reset` to start over. |
| Invalid config, or unreadable state database at startup | Notifies once and waits for a fix, rather than restarting every minute. |
| Site down or schema changes | Source failure, or the bad row is skipped and the snapshot is marked incomplete. Calendar untouched. |
| Site serves stale cache | Retry with a cache-buster, then discard the page and mark incomplete. Everything else still applies, and deletes do not run. |
| Token revoked or expired | Notification, `status` shows the failure, keeps retrying. `eventsync auth` fixes it. |
| Google quota hit mid-sync | Cycle stops, resumes next interval. Soonest events were added first. |
| Machine asleep | Catches up on wake. |

## 12. Known limitations

- A crash in the moment between deleting a removed event and recording it (only with
  `on_removed = "delete"`) leaves it looking deleted by the user, so it won't return if the event
  later reappears on the site.
- With `on_removed = "delete"`, a single empty slice looks complete. The mass-removal guard covers
  the busy near-term slices, but not sparse far-future ones.
- A persistent Google outage during writes reports `partial` and retries hourly, without a
  notification, since it needs no action from the user.
- Retrying a `calendars.insert` whose response was lost can leave an empty extra calendar.

- A user deletion is only *detected* when the program next touches that event, which is fine
  because the program never re-creates an event it has a record of.
- Edits to the title or time made in Google are overwritten if the source later changes that
  event. Unchanged events are never rewritten.
- Repeating series appear as individual events rather than a single Google recurring event, so
  editing "all occurrences" in Google does not apply. The feed itself models them this way.
- The feed behaviors in §2 are observed, not documented, and could change. The live tests and
  completeness checks exist to surface that.
