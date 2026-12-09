# ADR 5: Long-running daemon rather than launchd StartInterval

**Status:** accepted

**Context.** launchd can run a one-shot command on an interval, which is simpler and holds no memory
between runs.

**Decision.** A long-running process under `KeepAlive`, with its own scheduler.

**Why.** Per-source intervals need one scheduler regardless. Failure backoff and "notify only on
transition" need state across cycles. The interval lives in the app config rather than requiring a
plist reinstall.

**Consequences.** Must handle wall-clock jumps across laptop sleep, and must never exit on a
persistent error, since that would crash-loop under `KeepAlive`. The one-shot `eventsync sync`
still exists for manual runs and for anyone who prefers cron.
