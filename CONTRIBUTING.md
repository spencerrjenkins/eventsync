# Contributing

```sh
uv sync                 # Install dependencies.
uv run pre-commit install
make check              # Everything CI runs.
```

| Command | Does |
|---|---|
| `make test` | Unit, contract and integration tests with coverage. Offline. |
| `make lint` | Ruff lint and format check. |
| `make types` | `mypy --strict` on source and tests. |
| `make live` | Checks against the real site. Needs network, not credentials. |
| `make native` | Starts the app on the real macOS windowing system, off screen. |
| `make screenshots OUT=folder` | Renders every screen with sample data, in light and dark. |
| `make format` | Apply formatting and auto-fixes. |

## Conventions

- **Layering is enforced** by `tests/unit/test_architecture.py`. `domain` depends on nothing, and
  `sync` depends only on `domain`. Concrete classes are wired together only in `app.py`.
- **The app is two layers.** Anything a person could want without a window belongs in `control/`,
  which has no Qt and is tested without it. `gui/` only arranges widgets, and reaches the engine
  through `control/`. Tests enforce both.
- **Long work goes through `gui.tasks.Task`.** Never touch a widget off the interface thread. Qt
  objects must also be destroyed on it, which is why tasks keep themselves alive and why
  `gui.collector` moves garbage collection there. Both prevented real aborts.
- **Keep decisions pure.** New sync logic belongs in `planner.py` where possible, with table or
  property tests.
- **Test through the real Google client.** `tests/fakes.py` provides a fake server behind
  `googleapiclient`. Extend it to mirror real API behavior, rather than mocking the sink.
- **Fix bugs test-first.** Warnings are errors in the test suite, which has caught real leaks.
- **Record significant decisions** in `docs/adr/`.
- **Never change `ID_NAMESPACE`** in `sinks/google/mapper.py`, or the format of source keys. Either
  would orphan every event on every existing calendar. A pinned test guards this.
- **Schema changes** append to `MIGRATIONS` in `state/sqlite.py`. Never edit an existing entry.
- **Changing the fingerprint inputs** makes every event rewrite once. Bump `FINGERPRINT_VERSION`
  deliberately, and note it in the changelog.

## Tests and your real account

An automatic fixture in `tests/conftest.py` points every test at a temporary home folder and replaces
`launchctl`, so running the suite cannot reach your real sign-in, history, settings or login items.
`tests/unit/test_isolation.py` fails if that stops being true.
