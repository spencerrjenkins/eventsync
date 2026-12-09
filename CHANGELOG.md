# Changelog

Format based on [Keep a Changelog](https://keepachangelog.com/). This project uses
[semantic versioning](https://semver.org/).

## [0.1.0] - Unreleased

### Added

- Sync engine with durable SQLite state, crash-safe deterministic event IDs, change detection,
  user-deletion respect, and safeguarded removal.
- LiveWhale source, including support for events.berkeley.edu.
- Google Calendar sink, using a dedicated calendar and least-privilege OAuth scopes.
- Background daemon with a launchd agent, per-source intervals and failure notifications.
- CLI: `init`, `auth`, `sync`, `run`, `status`, `doctor`, `reset`, `service`.
- Plugin system for adding sources.
- Durable tracking of cross-posted copies, so they cannot split into separate entries.
- Desktop app (`eventsync[gui]`): Setup Assistant, Overview, Run, Events, Sites with a live filter
  preview, Activity, Health Check, Settings and a menu bar item. See `docs/GUI-DESIGN.md`.
- `eventsync gui` and `eventsync app install|uninstall`.
- The agent applies config changes without a restart, and can be paused and stopped from the app.
- State schema 3: event titles, places and links, and the run history queries the app needs.

### Changed

- `eventsync doctor` uses the same checks as the app's Health Check.
- A sync that a person pauses carries on as soon as it is resumed.

### Fixed

- A failed `launchctl bootstrap` no longer leaves the agent definition behind.
- Links from a website open only if they are ordinary web pages (`http` or `https`).
- Detailed logging no longer records what signing in to Google sends.
- A sync or preview can be stopped while it is still reading the website, not only while writing.
- A sign-in that finishes during a token refresh is no longer overwritten by the older token.
- Saving through a symbolic link keeps the link.
- A token file holding valid JSON of the wrong shape counts as unreadable, rather than crashing.
- The Health Check offers to open Google Cloud when the Calendar API is off, not to sign in again.
