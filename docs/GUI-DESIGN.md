# eventsync: desktop app design

This document decides what the desktop app contains, why, and how it is built. It is written for
anyone changing the app. [DESIGN.md](DESIGN.md) covers the sync engine underneath.

## 1. Who it serves and what they are trying to do

One person, on their own Mac, who wants a calendar full of campus events and does not want to think
about it. They open the app rarely. Most visits are short and have one of these goals:

| # | Goal | Question in their head | How often |
|---|---|---|---|
| J1 | Get it working | "How do I even connect this to Google?" | Once |
| J2 | Check on it | "Is it working? When did it last run?" | Often, for seconds |
| J3 | Decide what comes in | "Why is my calendar full of building hours?" | Early, then rarely |
| J4 | Make it run now | "Add the new stuff now, but show me first." | Occasionally |
| J5 | Fix a problem | "It says something is wrong. What do I do?" | Rarely, but matters most |
| J6 | Change a setting | "Check every hour instead." | Rarely |
| J7 | Understand a result | "Where did that event go? Why is it missing?" | Rarely |
| J8 | Temporarily stop it | "Leave my calendar alone this week." | Rarely |
| J9 | Add another site | "This other university uses the same system." | Rarely |

The program runs for months unattended, so J2 and J5 decide whether it is trusted. Setup (J1) is the
largest barrier: from the command line it takes ten steps across a terminal, the Google Cloud console
and a browser, so it gets its own guided flow.

## 2. Research

**Apple's guidance.** Direct fetches of these pages returned only their titles, so the points below
come from excerpts returned by a site-restricted search of Apple's documentation.

- [Settings](https://developer.apple.com/design/human-interface-guidelines/patterns/settings/): keep
  settings few; put them in the App menu rather than a toolbar button; use toolbar panes; dim the
  minimize and zoom buttons. [Keyboards](https://developer.apple.com/design/human-interface-guidelines/keyboards):
  Command-Comma opens them.
- [The menu bar](https://developer.apple.com/design/human-interface-guidelines/the-menu-bar): let
  people decide whether an extra appears; show a menu rather than a popover; never rely on the extra
  being visible, because the system hides extras; offer the same features elsewhere, such as a Dock
  menu.
- [Progress indicators](https://developer.apple.com/design/human-interface-guidelines/progress-indicators.md):
  prefer determinate indicators, because they let people decide whether to wait.

**Usability principles.** [Nielsen's heuristics](https://www.nngroup.com/articles/ten-usability-heuristics/)
are used as a review checklist in section 9.

**What comparable background tools expose.**

| Product | Lesson taken |
|---|---|
| [Dropbox](https://help.dropbox.com/sync/pause-resume) | Timed pause that resumes itself, and a message saying when |
| [Carbon Copy Cloner dashboard](https://support.bombich.com/hc/en-us/articles/20686467217687-Monitoring-backup-tasks-with-the-CCC-Dashboard) | Menu bar app showing status and running tasks, with start, stop and pause, and an alert state after errors |
| [Carbon Copy Cloner history](https://bombich.com/en/kb/ccc/6/how-find-out-when-backup-last-ran-ccc-task-history) | A per-run history with statistics and error details |
| [Time Machine](https://support.apple.com/en-us/104984) | Latest result at the top of the menu; a very short settings list |
| [Syncthing](https://en.wikipedia.org/wiki/Syncthing) and its [tray tools](https://github.com/itsnateai/syncthingpause) | Status needs a reason and a time, for example why it is paused and until when |
| [Sync state pattern](https://uxpatternsguide.com/patterns/sync-state/) | Per-item status when items differ; last success when freshness matters; never move focus because of a background update |

These are small samples and some are community projects. They suggest patterns rather than prove them.

## 3. What the app includes

Each item exists because a goal needs it, or because this program's behavior would otherwise be
invisible or dangerous.

### Main window

| Page | Contents | Goals |
|---|---|---|
| **Overview** | One sentence of status with the reason and next time; problems with a button that fixes each; each site's last and next sync; counts of what is on the calendar | J2, J5 |
| **Run** | Sync now, Preview, Try a few; live progress with a real percentage and Stop; the list of what will change or just changed | J4, J7 |
| **Events** | Everything the program remembers, searchable, filtered by state, with the reason for each; retry a refused event; allow a deleted one back; open on the website | J7, J5 |
| **Sites** | Add or remove sites; schedule, calendar, what to do when an event disappears; the filter editor with a live count | J3, J6, J9 |
| **Activity** | Every past run with its counts and any problem; the log, searchable and following live | J7, J5 |
| **Health Check** | Each prerequisite tested for real, in plain language, with a fix button | J5 |

### Setup Assistant

Seven short steps. Each reads the real state on entry, so it can be reopened at any time and a
finished step simply shows as done:

1. Welcome: what will happen, and what will not.
2. Choose the site and calendar, pre-filled for Berkeley.
3. Create Google credentials: exact steps, a button for each console page, and a file chooser that
   checks the file before accepting it.
4. Connect Google: opens the browser, waits, can be cancelled.
5. Choose what to add: a real preview from the live site, with the common choices.
6. Try a few: adds five events and opens Google Calendar so the result can be checked.
7. Turn on background sync.

This is the "guided" part of the interface. Step 6 exists because real Google behavior cannot be
assumed correct until it has been seen, and five entries are easy to delete.

### Menu bar item

A menu, following Apple's guidance. The first lines are status, then Sync Now, Pause (1 hour, until
tomorrow, until resumed) or Resume, Open eventsync, Open Google Calendar, Settings, and Quit. It can be
turned off in Settings. The Dock menu offers the same main commands, and everything is also available
in the main window, because the system may hide menu bar items.

### Settings window (Command-Comma)

Deliberately short, and limited to what is not specific to one site:

- **General:** background sync on or off, show in menu bar, open at login, failure notifications.
- **Google:** connection status, reconnect, disconnect, replace the credentials file.
- **Advanced:** log level, write speed, reveal the config file and data folder.

### What it deliberately leaves out

| Left out | Why |
|---|---|
| Editing events | Google Calendar is the editor, and the sync would overwrite changes anyway |
| A calendar view | Google Calendar and Calendar.app are better; a button opens it |
| Cron-style or per-weekday schedules | Events change slowly; an interval is enough |
| Pause at certain hours or on certain networks | Sync is tiny and invisible; nobody needs this |
| Theme or font settings | It follows the system appearance |
| Network options such as slice size and retry count | Tuned against the real site; exposing them only offers ways to break it. Still available in the TOML file |
| Removing already-added events when a filter tightens | A bulk delete on the calendar deserves its own design. The filter editor says plainly that it only affects new events |
| Automatic updates, accounts, or telemetry | This is a local personal tool |

## 4. Behavior rules

These hold everywhere and are enforced by tests where possible.

1. **The first line always says what is true.** Status gives a state, a reason and a time: "Paused
   until 3:00 PM", not "Paused". Color is never the only signal.
2. **Nothing writes to the calendar without a clear request.** Preview never writes, and Sync Now shows
   a confirmation when a run would add many entries, with an estimate of the time it takes.
3. **Every problem names the fix.** A raw `AuthError` never appears as the main message. Each known
   failure maps to a plain explanation and, where possible, a button. Details remain one click away.
4. **Destructive actions state exactly what will and will not happen,** and require a confirmation
   whose button names the action. "Forget" says the calendar entries remain.
5. **Quitting the app does not stop syncing, and the app says so.** The window and the background agent
   are separate, and the distinction is shown in plain words.
6. **The interface never blocks.** Anything that can touch the network or take time runs on a worker
   thread and can be stopped.
7. **A background update never moves focus or discards typing.** Editors hold a private draft.
8. **Unsaved changes are never lost silently,** and another program's changes are never overwritten
   silently.
9. **The app must open even when everything is broken:** invalid config, missing database, Google
   revoked. It is the tool for fixing those things.
10. **Follow the platform.** Native controls, native menu roles, system dark mode, full keyboard use and
    VoiceOver names.

### When settings take effect

Site settings use an explicit **Save** and **Revert**, shown with an unsaved-changes indicator. Apple's
general preference is for changes that apply immediately, but here a half-typed value could trigger a
daemon reload, and one save can change what is written to a real calendar. App-level settings in the
Settings window are simple toggles and apply immediately.

## 5. Choosing the toolkit

| Option | Look on macOS | One language | Testing | Install | Verdict |
|---|---|---|---|---|---|
| **PySide6 (Qt)** | Native controls drawn by the system | Yes | pytest-qt drives real widgets | Large, but one pip extra | **Chosen** |
| SwiftUI | Best possible | No: needs a JSON bridge and a build step | Separate stack, config validation duplicated | Requires Swift to build | Rejected for now |
| pywebview or local web server | Must be imitated in CSS | Mostly | Playwright, browser install | Small | Rejected: looks like a web page; a server adds a local attack surface |
| Toga | Native | Yes | [Thinner ecosystem](https://www.pythonguis.com/faq/which-python-gui-library/) | Small | Rejected: fewer of the complex views needed here |
| Tkinter, Textual | Not native; a terminal | Yes | Limited | Small | Rejected: fails "professional-looking" for a Mac app |

Tested on this Mac rather than assumed (macOS 27.2, PySide6 6.12.1): the Cocoa platform loads, the
`macos` style draws native controls, the menu bar is available, SF Symbols load by name, and dark mode
works. See [ADR 0006](adr/0006-pyside6-desktop-app.md).

**Known risk.** [Qt 6.12 documents support through macOS 26](https://doc.qt.io/qt-6/supported-platforms.html),
and this Mac runs 27, so it works but is not formally certified. Liquid Glass is not drawn by Qt's
widgets as fully as by SwiftUI, so the app looks native but is not pixel-identical to a new SwiftUI app.
The toolkit-free `control` layer (section 6) means a future SwiftUI front end would replace only `gui/`.

**Install size.** PySide6-Essentials takes about 350 MB. It is an optional extra (`eventsync[gui]`), so
the command-line program and daemon do not need it.

## 6. Architecture

```mermaid
flowchart TB
  subgraph gui_process[App process]
    GUI["gui/: windows, pages, menu bar (Qt)"]
    CTRL["control/: Console, settings editor, assessment, operations (no Qt)"]
    GUI --> CTRL
  end
  subgraph agent[Background agent process]
    SCHED[Scheduler]
  end
  ENGINE["SyncService, SQLite store, sources, sinks"]
  CTRL --> ENGINE
  SCHED --> ENGINE
  CTRL -- "control.json: pause, stop" --> SCHED
  SCHED -- "agent-status.json: progress, next due" --> CTRL
  CTRL -- "config.toml, atomically" --> SCHED
```

Rules, enforced by the architecture test:

- Only `gui/` imports Qt.
- `gui/` reaches the engine only through `control/`, so all logic can be tested without a window.
- `control/` knows nothing of pages, widgets or threads. Its operations are blocking functions that
  accept `on_progress` and `should_stop`, and the GUI decides where to run them.
- The base install must work with Qt absent. `eventsync gui` imports it lazily, and reports how to
  install it if it is missing.

### Talking to the background agent

The app and the agent are separate processes, because syncing must continue with no window open and
launchd manages the agent's life. A local socket or server would give richer messages, at the price of
a protocol, reconnection logic and a security boundary. Everything required can be done with files, so
it is: see [ADR 0007](adr/0007-file-based-agent-control.md).

| Need | Mechanism |
|---|---|
| App tells agent to pause or stop | `control.json`, written atomically by the app, read by the agent on every tick and before every write |
| Agent tells app its progress and next run times | `agent-status.json`, written atomically by the agent at each change, throttled to about once a second |
| Settings changes reach the agent | The agent notices `config.toml` changing and reloads. An invalid file keeps the old settings running and is reported |
| History and event state | The SQLite database, already safe for several processes in WAL mode |
| Only one sync at a time | The existing `sync.lock` |
| Is the agent running? | The launchd definition exists, and the PID in the status file is alive |

Any of these files may be missing or corrupt. Readers treat that as "no information", never as a crash.

### When the user clicks Sync Now

The app runs the sync itself on a worker thread, using the same `SyncService` as the agent. That works
when the agent is off, gives immediate progress, and lets Stop act directly. The `sync.lock` prevents
overlap. If the agent is already syncing, the app shows the agent's progress instead of failing, and
Stop asks the agent through `control.json`. Once a manual run has succeeded, the agent sees the newer
last-success time and moves its own schedule rather than polling again straight away.

### Editing the config file

The TOML file is shared with people who edit it by hand, and it holds comments worth keeping, so:

- Edits go through `tomlkit`, which keeps comments and formatting.
- The result is validated with the same models the program loads with, before anything is written.
- Writing is atomic, and the previous version is kept as `config.toml.bak`.
- If the file changed since the editor read it, the save stops and reports a conflict.

### Engine changes this requires

| Change | Why |
|---|---|
| State schema v3: event title, location and URL | The Events page cannot show events the database only knows by ID |
| `SyncService` progress callback | Real percentages |
| Store queries for run history and event rows; retry and allow-back operations | Activity and Events pages |
| Scheduler: pause, status publishing, config reload, respect for manual runs | Cross-process control |
| Regex validation in `FilterConfig` | A bad pattern must be reported as a config error, not crash a sync |
| `[notifications]` config | Failure notifications setting |
| `doctor` moved into `control/diagnostics` | The CLI and Health Check must not disagree |
| Plugin `display_name`, and forms generated from `options_model` | A new site type gets its settings form without GUI code |

## 7. Visual design

- **Structure:** a sidebar with a detail area, the arrangement of System Settings and most current Mac
  apps. Content is arranged in rounded groups of rows.
- **Native first:** real controls in the `macos` style, SF Symbols, and the system font. Custom styling
  is limited to the sidebar, groups and status colors. Colors come from the live palette and are
  recomputed when the appearance changes.
- **Hierarchy:** one large statement per page, then detail. No dashboards of equal-weight tiles.
- **Status colors** are checked against WCAG contrast in both appearances, and always paired with an
  icon and words.
- **Empty states** explain what will appear and offer the next action.

The app runs from a small generated bundle in `~/Applications`, so it has its own name and icon in the
Dock, Spotlight and the menu bar. `eventsync app install` creates it.

## 8. Testing

| Level | What it establishes | Tools |
|---|---|---|
| `control/` unit tests | Status logic, problem mapping, setup assessment, config round trips including property tests | pytest, hypothesis |
| Page tests | Real widgets, driven by real clicks and keys, against a fake console | pytest-qt, offscreen |
| End-to-end GUI | The real window against the real store and engine, a stub feed and the fake Google server, including the whole Setup Assistant | pytest-qt |
| Cross-process | A real agent subprocess obeying pause, stop and config reload, and reporting status | subprocess |
| Design invariants | Over every page, in both appearances: no clipped text, no unnamed controls, tab reachability, status color contrast | custom walker |
| Native smoke | The Cocoa platform really loads the app, with menu roles merged | marker `native`, in a subprocess |
| Visual review | Screenshots of every page in light and dark, rendered with the real macOS style | `scripts/screenshots.py` |
| Mutation testing | The safety rules are really protected by tests | Hand-picked mutations, as for the engine |
| Independent review | A reviewer without my assumptions | Separate agent |

Windows are rendered with `WA_DontShowOnScreen` during native runs, so tests do not take over the
screen.

## 9. Review checklist

| Heuristic | How it is met |
|---|---|
| Visibility of system status | Overview, menu bar, determinate progress |
| Match with the real world | "Sites" and "calendar entries"; no fingerprints, cycles or sinks in the main text |
| User control and freedom | Stop, Revert, Cancel at every step, retry, allow back |
| Consistency and standards | Native menus and roles, ⌘, and ⌘Q, sheets for confirmation |
| Error prevention | Validation while typing, preview, large-run confirmation, conflict detection |
| Recognition rather than recall | Facet values listed with counts, rather than typed from memory |
| Flexibility and efficiency | Shortcuts for pages and commands; TOML remains available |
| Aesthetic and minimalist design | The exclusions in section 3 |
| Recover from errors | The problem mapping, with fix buttons |
| Help and documentation | Help menu to the local guides, and inline explanation in the assistant |

## 10. Known limitations

- Tightening a filter does not remove events already added.
- Deleting a calendar is slow on Google's side. A calendar deleted through the API kept answering, and kept
  accepting new events, for at least seven minutes (seen in December 2026). During that time eventsync can't
  tell, so it may sync into it. It reports the calendar as gone once Google does.
- Started with `eventsync gui`, the application menu says "eventsync", but macOS still calls the process
  "python", as Activity Monitor shows. `eventsync app install` gives a launcher that exists to correct this.
- Renaming a site's calendar in the app changes what a new calendar would be called. It does not
  rename one already created on Google.
- Moving a site from an existing calendar to a separate one in the app makes the new calendar. The same
  change made by editing `config.toml` by hand does not: the site keeps using the calendar it remembers.
- Quitting through the Dock or by logging out discards unsaved site changes without asking, because a
  window that refused to close would cancel the logout.
- The app bundle is an unsigned local launcher, not a distributable app. It would need signing and
  packaging before being given to other people.
- macOS shows the agent under "Python" in Login Items, because launchd runs the interpreter.
- A PID in the status file can in principle be reused after a crash, which could briefly report the agent
  as running. launchd restarts the agent, which rewrites the file.
