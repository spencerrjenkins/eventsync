# eventsync

Keeps a Google Calendar filled with the events listed on a website. It runs quietly in the
background on your Mac, checks the site on a schedule, remembers what it has already added, and
adds whatever is new.

It ships with support for [events.berkeley.edu](https://events.berkeley.edu) and any other site
built on the LiveWhale CMS. New kinds of site can be added as plugins.

## What it does to your calendar

- Events go into a **dedicated calendar**, so you can hide them all with one click. They never
  mix with your own events unless you configure that.
- Events show you as **free**, and create **no notifications**, so they will not affect your
  availability or set off reminders. No one is ever invited or emailed.
- If an event changes on the site, its calendar entry is updated.
- If you delete an entry, it **stays deleted**.
- A canceled event stays on your calendar, titled `CANCELED: ...`.
- Events that are already over are left alone, and are not added.

## Setup with the desktop app

You need macOS, [uv](https://docs.astral.sh/uv/), and about ten minutes. The app adds about 350 MB.

```sh
uv tool install '.[gui]'    # Install the program and the app.
eventsync app install       # Optional: add it to ~/Applications, for Spotlight and the Dock.
eventsync gui               # Open it.
```

The Setup Assistant walks you through choosing a site, connecting Google, choosing what to add,
trying five events, and turning on background sync. Closing the window keeps it in the menu bar.
Quitting the app never stops background sync: that is a separate program, which the app controls.

| Page | What it's for |
|---|---|
| **Overview** | Whether everything is working and, if not, one button to fix it. |
| **Run** | See what a sync would change, try 5 events, sync now, or stop. Nothing is added by a preview. |
| **Events** | Everything known, and why. Retry an event Google refused, or allow back one you deleted. |
| **Sites** | What to add, seen against the site's real events. Also the schedule, calendar and more sites. |
| **Activity** | Every past run, and a searchable log. |
| **Health Check** | Tests each thing eventsync depends on, for real, and changes nothing. |

**Settings** (⌘,) has background sync, the menu bar item, opening at login, notifications, the Google
connection and logging. Your settings stay in the same `config.toml` as before, so hand edits and the
app work together, comments are kept, and the running agent picks up changes within 30 seconds.
Changes made by the app on the Sites page are private until you press Save. A run of more than 50
changes asks first. See [GUI-DESIGN.md](docs/GUI-DESIGN.md) for why it is designed this way.

## Setup from the command line

You need macOS, [uv](https://docs.astral.sh/uv/), and about ten minutes.

```sh
# 1. Install the command.
uv tool install .

# 2. Create a config file, then preview what would be added. No Google account needed yet.
eventsync init
eventsync sync --dry-run

# 3. Connect Google. This needs a credentials file: follow docs/setup-google.md.
eventsync auth
eventsync doctor

# 4. Try a handful of events and look at them in Google Calendar.
eventsync sync --limit 5

# 5. Run in the background from now on, including after restarts.
eventsync service install
eventsync status
```

The first full sync adds about 1,500 events at a deliberately gentle pace, taking about 15 minutes.
If it is interrupted, it picks up where it left off.

## Choosing what gets added

The site lists everything, including a lot of building hours and team practices. Edit the config
file (`eventsync init` prints its location), then run `eventsync sync --dry-run` to see the effect.

```toml
[sources.filter]
# Keep only these. Within one category any match counts; across categories all must match.
include = { event_type = ["Lectures", "Performing Arts", "Films"] }
# Drop these. This always wins over include.
exclude = { group = ["Recreational Sports"] }
# Drop by title, using regular expressions that ignore case.
title_exclude = ["^Open Rec", "^Building Hours"]
```

| Category | Example values |
|---|---|
| `event_type` | Academic, Exhibits, Films, Lectures, Performing Arts, Sports, Other |
| `audience` | Students, Faculty, Staff, Alumni, Public, Prospective Students |
| `group` | Library, Recreational Sports, College of Chemistry (about 75 others) |
| `tag` | Free-form, such as Arts or humanities (about 170 others) |
| `online` | Online only, Hybrid |

Filters only decide what gets **added**. Narrowing a filter later does not remove anything that is
already on your calendar. To remove events, delete them in Google Calendar, or delete the whole
calendar and start over with `eventsync reset`.

## Configuration reference

Per source, under `[[sources]]`:

| Option | Default | Meaning |
|---|---|---|
| `id` | required | Short name, using lowercase letters, digits, `-` and `_`. Never change it: it is part of each event's identity. |
| `type` | required | `livewhale` |
| `interval` | `6h` | How often to check, such as `30m`, `6h` or `1d`. The minimum is `15m`. |
| `horizon_days` | `365` | How far ahead to look. |
| `calendar_name` | | Create and use a dedicated calendar with this name. |
| `calendar_id` | | Use an existing calendar instead, such as `primary`. Set exactly one of these two. |
| `calendar_timezone` | `America/Los_Angeles` | Time zone of a newly created calendar. |
| `on_removed` | `keep` | When a future event disappears from the site: `keep` it or `delete` it. |
| `max_removal_fraction` | `0.2` | With `delete`, refuse to remove more than this share at once, in case of a site problem. |
| `max_attempts` | `5` | Stop retrying an event Google keeps refusing, until the event changes. |
| `collapse_duplicates` | `true` | Add one entry for cross-posted events with the same title, time and location. |
| `enabled` | `true` | Set to `false` to pause this source. |

For `type = "livewhale"`, under `[sources.options]`:

| Option | Default | Meaning |
|---|---|---|
| `base_url` | required | The site's address. |
| `timezone` | `America/Los_Angeles` | Used to work out date ranges. |
| `default_duration_minutes` | `60` | Length assumed for events with no listed end time. |
| `slice_days` | `30` | Days covered per request. |

Global:

| Option | Default | Meaning |
|---|---|---|
| `google.client_secrets_file` | `client_secret.json` | Relative paths are next to the config file. |
| `google.writes_per_second` | `2` | How fast to write to Google. |
| `logging.level` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. |

The running agent notices a changed config within 30 seconds, and needs no restart. If an edit is
invalid, it keeps the previous settings and tells you.

## Commands

| Command | Purpose |
|---|---|
| `eventsync sync [--dry-run] [--limit N] [--source ID]` | Sync once now. |
| `eventsync status` | Show health, last success, and event counts. |
| `eventsync doctor` | Check config, credentials and connectivity. Writes nothing. |
| `eventsync auth` | Connect or reconnect Google. |
| `eventsync service install` / `uninstall` | Start or stop background operation. |
| `eventsync reset SOURCE` | Forget local state for a source. |
| `eventsync run` | Run the scheduler in the foreground. The background agent uses this. |
| `eventsync gui [--background]` | Open the desktop app, or start it in the menu bar only. |
| `eventsync app install` / `uninstall` | Add or remove the launcher in `~/Applications`. |

Having a problem? See [docs/operations.md](docs/operations.md).

## Documentation

- [Setting up Google access](docs/setup-google.md)
- [Operations and troubleshooting](docs/operations.md)
- [Adding a new website](docs/adding-a-source.md)
- [Design](docs/DESIGN.md), [desktop app design](docs/GUI-DESIGN.md) and
  [decision records](docs/adr/)
- [Contributing](CONTRIBUTING.md)
