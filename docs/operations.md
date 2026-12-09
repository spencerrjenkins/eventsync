# Operations and troubleshooting

In the desktop app, start with the Overview and then Health Check. From the command line, start with
`eventsync status` and `eventsync doctor`. They use the same checks.

## Where things are

On macOS, by default:

| What | Where |
|---|---|
| Config and `client_secret.json` | `~/Library/Application Support/eventsync/` |
| State database and Google token | `~/Library/Application Support/eventsync/` |
| What the agent is doing, and what the app has asked of it | `agent-status.json`, `control.json`, same folder |
| The app's own preferences and single-instance lock | `app-preferences.json`, `app.lock`, same folder |
| Logs | `~/Library/Logs/eventsync/eventsync.log` |
| Background agent definition | `~/Library/LaunchAgents/com.github.eventsync.agent.plist` |
| Opening the app at login | `~/Library/LaunchAgents/com.github.eventsync.app.plist` |
| The app's launcher | `~/Applications/eventsync.app` |

Setting `EVENTSYNC_HOME` puts everything except the agent definition in one folder.

## Common problems

**I got a "eventsync: ... is failing" notification.** You get one when a source starts failing, and
one when it recovers. Run `eventsync status` to see why. It retries by itself, so a network problem
needs no action.

**"Google rejected the saved token".** Run `eventsync auth`. The daemon picks up the new token
without a restart. If this recurs about weekly, your project is in Testing status: see
[setup-google.md](setup-google.md).

**"calendar ... no longer exists".** The calendar was deleted or is no longer accessible. Nothing is
lost if it's a temporary access problem, since syncing resumes once it's back. To start over with a
new one, run `eventsync reset SOURCE`. Syncing won't recreate it by itself, because you may have
deleted it on purpose.

**Nothing new appears.** Check `eventsync sync --dry-run`. If it reports events skipped by filters,
adjust the filter. An event you deleted yourself will never come back.

**Warnings about stale data or skipped rows.** The site sent something unexpected. Anything usable is
still applied, stale pages are ignored, and deletions pause for that cycle. If it persists after a few hours, the site
may have changed: run `uv run pytest -m live` from the project folder.

**The sync stopped early with a rate or quota error.** It's safe to ignore. It resumes within an
hour, and the soonest events were added first.

## Common tasks

**Stop syncing, keeping everything:** turn off background sync in the app, or run
`eventsync service uninstall`. To stop one source, clear "Sync this site", or set `enabled = false`.

**Pause for a while:** Sync > Pause in the app or its menu bar item. A sync in progress stops before
its next write, and carries on as soon as you resume. The agent acts on this within 30 seconds if it
is between syncs.

**Apply a config change:** nothing to do. The agent notices within 30 seconds. An invalid file is
reported, and the previous settings stay in force.

**Undo the app's last settings change:** the previous version is at `config.toml.bak`. If the file
is broken the Overview offers to restore it. Restoring keeps the file it replaces as
`config.toml.replaced`, so hand edits can still be recovered from there.

**Start completely over:**

1. Delete the calendar in Google Calendar.
2. Run `eventsync reset SOURCE`.
3. Run `eventsync sync`.

**Upgrade:** `uv tool install --force '.[gui]'`, then `eventsync service install`, and
`eventsync app install` if you use the launcher. The state database migrates itself.

**Remove the app, keeping background sync:** `eventsync app uninstall`, then
`uv tool install --force .` to drop the app's dependencies.

**Back up:** copy the state database while the agent is stopped. It is also safe to lose (below).

## If the state database is lost

Event IDs are derived from the event itself, so nothing gets duplicated within the same calendar.

- **Using `calendar_id`:** just run a sync. Existing entries are recognized and tracking resumes.
- **Using `calendar_name`:** the program no longer knows which calendar it made, and its narrow
  permission can't list your calendars, so it would create a second one. To reconnect to the old
  one instead:
  1. Find the old calendar's ID in Google Calendar, under its settings, in **Integrate calendar**.
  2. In the config, replace `calendar_name` with `calendar_id = "that-id"`.
  3. Run `eventsync auth`, since this mode needs a different permission.
  4. Run `eventsync sync`.

## Inspecting state directly

```sh
sqlite3 ~/Library/Application\ Support/eventsync/state.sqlite3 \
  "SELECT started_at, outcome, created, updated, failed, detail FROM runs ORDER BY id DESC LIMIT 10"

sqlite3 ~/Library/Application\ Support/eventsync/state.sqlite3 \
  "SELECT key, failure_count, last_error FROM events WHERE failure_count > 0"
```
