# 7. Control the background agent through files

**Status:** accepted

## Context

The app must pause and stop the agent, show its progress, and have it pick up new settings. They are
separate processes, and either may be absent at any moment.

## Decision

Use two small JSON files, each with one writer and replaced atomically: `control.json` (app to agent)
and `agent-status.json` (agent to app). The agent also watches `config.toml`. Readers treat a missing or
corrupt file as "no information".

## Alternatives

- **A Unix socket or local HTTP server:** faster, but adds a protocol, reconnection handling and a
  security boundary. Nothing here needs sub-second response.
- **SQLite tables:** transactional, but status updates would contend with sync writes, and a schema
  mismatch between versions would block the very tool used to diagnose it.
- **Restart through `launchctl kickstart`:** would apply settings, but ignores hand edits, and kills
  work in progress.

## Consequences

- The app works identically whether the agent is running, stopped or never installed.
- Commands take effect at the next tick or the next calendar write, not instantly. The interface says
  so. Pausing a sync in progress stops it before its next write.
- Hand edits to `config.toml` take effect without a restart too.
