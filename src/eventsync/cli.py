"""Command-line interface."""

from __future__ import annotations

import os
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from eventsync import __version__
from eventsync.app import build_service
from eventsync.config import SAMPLE_CONFIG, AppConfig, AppPaths, SourceConfig, load_config
from eventsync.control.bundle import build_bundle, default_bundle_path, remove_bundle
from eventsync.control.diagnostics import run_checks
from eventsync.daemon.launchd import LaunchdService
from eventsync.daemon.lock import FileLock, LockBusyError
from eventsync.daemon.runner import run_daemon
from eventsync.domain.errors import EventSyncError
from eventsync.sinks.google.auth import run_consent_flow
from eventsync.state.sqlite import SqliteStateStore
from eventsync.support.clock import SystemClock
from eventsync.support.http import HttpClient
from eventsync.support.logging import configure_logging
from eventsync.support.notify import default_notifier
from eventsync.sync.service import SyncReport

app = typer.Typer(
    help="Sync website event listings into Google Calendar.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
service_app = typer.Typer(help="Manage the background agent.", no_args_is_help=True)
app.add_typer(service_app, name="service")
app_app = typer.Typer(help="Manage the desktop app launcher.", no_args_is_help=True)
app.add_typer(app_app, name="app")

SourceOption = Annotated[str | None, typer.Option("--source", help="Only this source id.")]
_PREVIEW_ROWS = 15
_GUI_MISSING = (
    "the desktop app isn't installed. Install it with: uv tool install 'eventsync[gui]' "
    "or pip install 'eventsync[gui]'"
)


@dataclass(frozen=True, slots=True)
class _Context:
    paths: AppPaths
    config_override: Path | None = None

    def config(self) -> AppConfig:
        return load_config(self.paths.config_file)


def _fail(message: str) -> typer.Exit:
    typer.secho(f"error: {message}", fg=typer.colors.RED, err=True)
    return typer.Exit(code=1)


def _select(config: AppConfig, source_id: str | None) -> list[SourceConfig]:
    sources = config.enabled_sources
    if source_id is None:
        return sources
    matches = [s for s in config.sources if s.id == source_id]
    if not matches:
        raise _fail(f"no source named {source_id!r}")
    return matches


def _show_version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit


@app.callback()
def main(
    ctx: typer.Context,
    config: Annotated[Path | None, typer.Option(help="Path to the config file.")] = None,
    _version: Annotated[
        bool,
        typer.Option("--version", callback=_show_version, is_eager=True, help="Show the version."),
    ] = False,
) -> None:
    ctx.obj = _Context(AppPaths.default(config), config.resolve() if config else None)


@app.command()
def init(ctx: typer.Context) -> None:
    """Write a starter config file."""
    path = ctx.obj.paths.config_file
    if path.exists():
        raise _fail(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SAMPLE_CONFIG, encoding="utf-8")
    typer.echo(f"Wrote {path}\nNext: follow docs/setup-google.md, then run `eventsync auth`.")


@app.command()
def auth(ctx: typer.Context) -> None:
    """Authorize access to Google Calendar in a browser."""
    try:
        config = ctx.obj.config()
        run_consent_flow(
            config.google.client_secrets_file, ctx.obj.paths.token_file, config.required_scopes()
        )
    except EventSyncError as exc:
        raise _fail(str(exc)) from exc
    typer.echo(f"Authorized. Token saved to {ctx.obj.paths.token_file}")


@app.command()
def sync(
    ctx: typer.Context,
    source: SourceOption = None,
    dry_run: Annotated[bool, typer.Option(help="Show what would change; write nothing.")] = False,
    limit: Annotated[int | None, typer.Option(min=1, help="Apply at most this many.")] = None,
) -> None:
    """Run one sync cycle now."""
    paths: AppPaths = ctx.obj.paths
    clock = SystemClock()
    failed = False
    try:
        config = ctx.obj.config()
        configure_logging(config.logging.level, None if dry_run else paths.log_file, to_stderr=True)
        store = SqliteStateStore(paths.state_db)
        http = HttpClient(clock)
        try:
            with FileLock(paths.sync_lock):
                for source_config in _select(config, source):
                    service = build_service(config, source_config, paths, store, http, clock)
                    try:
                        report = service.preview() if dry_run else service.run(limit=limit)
                    except EventSyncError as exc:
                        failed = True
                        typer.secho(f"{source_config.id}: {exc}", fg=typer.colors.RED, err=True)
                        continue
                    _print_report(report, dry_run=dry_run)
        finally:
            http.close()
            store.close()
    except LockBusyError as exc:
        raise _fail("another sync is in progress; try again shortly") from exc
    except EventSyncError as exc:
        raise _fail(str(exc)) from exc
    if failed:
        raise typer.Exit(code=1)


def _print_report(report: SyncReport, *, dry_run: bool) -> None:
    plan = report.plan
    counts = Counter(str(action.kind) for action in plan.actions)
    typer.echo(f"{report.source}: {len(report.snapshot.events)} events from source")
    if dry_run:
        pending = ", ".join(f"{count} {kind}" for kind, count in sorted(counts.items()))
        typer.echo(f"  would apply: {pending or 'nothing'}")
    else:
        typer.echo(
            f"  outcome: {report.outcome}; created {report.created}, updated {report.updated}, "
            f"deleted {report.deleted}, failed {report.failed}"
        )
    typer.echo(
        f"  skipped: {plan.filtered_out} by filters, {plan.collapsed} cross-posted copies, "
        f"{plan.past} already over, {plan.gave_up} after repeated failures"
    )
    if plan.removals_blocked:
        typer.echo(f"  safety: blocked {plan.removals_blocked} removals (too many at once)")
    if not report.snapshot.complete:
        typer.echo(f"  warnings: {len(report.snapshot.warnings)} (see log); deletions disabled")
    if report.detail and report.outcome != "success":
        typer.echo(f"  stopped: {report.detail}")
    if dry_run:
        for action in plan.actions[:_PREVIEW_ROWS]:
            title = action.event.title if action.event else "(removed from source)"
            when = action.event.starts_at.date().isoformat() if action.event else "-"
            typer.echo(f"    {action.kind:<8}{when}  {title[:70]}")
        if len(plan.actions) > _PREVIEW_ROWS:
            typer.echo(f"    ... and {len(plan.actions) - _PREVIEW_ROWS} more")


@app.command()
def run(ctx: typer.Context) -> None:
    """Run in the foreground, syncing on schedule. launchd uses this."""
    paths: AppPaths = ctx.obj.paths
    configure_logging("INFO", paths.log_file, to_stderr=sys.stderr.isatty())
    try:
        run_daemon(ctx.obj.config, paths, SystemClock(), default_notifier())
    except LockBusyError as exc:
        raise _fail("the daemon is already running") from exc


@app.command()
def status(ctx: typer.Context) -> None:
    """Show the health of each source."""
    paths: AppPaths = ctx.obj.paths
    try:
        config = ctx.obj.config()
    except EventSyncError as exc:
        raise _fail(str(exc)) from exc
    typer.echo(f"agent: {'running' if LaunchdService().is_running() else 'not running'}")
    store = SqliteStateStore(paths.state_db)
    try:
        for source in config.sources:
            info = store.status(source.id)
            counts = ", ".join(f"{n} {state}" for state, n in sorted(info.counts.items()))
            typer.echo(f"{source.id}:")
            typer.echo(f"  calendar:     {info.calendar_id or '(not created yet)'}")
            typer.echo(f"  last attempt: {info.last_attempt or 'never'}")
            typer.echo(f"  last success: {info.last_success or 'never'}")
            typer.echo(f"  events:       {counts or 'none'}")
            if info.last_error:
                typer.echo(f"  last problem: {info.last_error}")
    finally:
        store.close()


@app.command()
def doctor(ctx: typer.Context) -> None:
    """Check configuration, credentials, and connectivity. Writes nothing."""
    paths: AppPaths = ctx.obj.paths
    clock = SystemClock()
    ok = True
    http = HttpClient(clock)
    try:
        for result in run_checks(ctx.obj.config, paths, http, clock):
            ok = ok and result.passed
            mark = typer.style("ok  " if result.passed else "FAIL",
                               fg="green" if result.passed else "red")  # fmt: skip
            detail = f": {result.detail}" if result.detail else ""
            typer.echo(f"[{mark}] {result.name}{detail}")
    finally:
        http.close()
    if not ok:
        raise typer.Exit(code=1)


@app.command()
def reset(
    ctx: typer.Context,
    source: Annotated[str, typer.Argument(help="Source id whose state to forget.")],
    yes: Annotated[bool, typer.Option("--yes", help="Skip the confirmation.")] = False,
) -> None:
    """Forget a source's local state. Does not touch Google Calendar."""
    if not yes:
        typer.confirm(
            f"Forget all state for {source!r}? Calendar entries remain, and a managed calendar "
            "would be created afresh on the next sync.",
            abort=True,
        )
    try:
        with FileLock(ctx.obj.paths.sync_lock):
            store = SqliteStateStore(ctx.obj.paths.state_db)
            try:
                store.reset(source)
            finally:
                store.close()
    except LockBusyError as exc:
        raise _fail("a sync is in progress; try again shortly") from exc
    typer.echo(f"State for {source!r} cleared.")


@service_app.command("install")
def service_install(ctx: typer.Context) -> None:
    """Start the agent now and at every login."""
    paths: AppPaths = ctx.obj.paths
    service = LaunchdService()
    try:
        ctx.obj.config()  # Refuse to install something that cannot start.
        service.install(paths.config_file.resolve(), paths.log_file.parent)
    except (EventSyncError, RuntimeError) as exc:
        raise _fail(str(exc)) from exc
    typer.echo(f"Installed {service.plist_path}\nLogs: {paths.log_file}")


@app.command()
def gui(
    ctx: typer.Context,
    background: Annotated[
        bool, typer.Option("--background", help="Start in the menu bar, with no window.")
    ] = False,
) -> None:
    """Open the desktop app."""
    try:
        from eventsync.gui.main import run_app  # noqa: PLC0415 - Qt is an optional extra.
    except ImportError as exc:
        raise _fail(_GUI_MISSING) from exc
    raise typer.Exit(code=run_app(ctx.obj.paths, start_hidden=background))


@app_app.command("install")
def app_install(ctx: typer.Context) -> None:
    """Add eventsync to ~/Applications, so it can be opened like any other app."""
    try:
        from eventsync.gui.icons import build_icns  # noqa: PLC0415 - Qt is an optional extra.
    except ImportError as exc:
        raise _fail(_GUI_MISSING) from exc
    destination = default_bundle_path()
    with tempfile.TemporaryDirectory() as folder:
        icon = build_icns(Path(folder))
        try:
            build_bundle(
                destination,
                sys.executable,
                config_file=ctx.obj.config_override,
                icon=icon,
                home=os.environ.get("EVENTSYNC_HOME"),
            )
        except OSError as exc:
            raise _fail(str(exc)) from exc
    typer.echo(f"Installed {destination}\nOpen it from Spotlight, Launchpad or the Finder.")


@app_app.command("uninstall")
def app_uninstall() -> None:
    """Remove eventsync from ~/Applications. Settings and history are kept."""
    destination = default_bundle_path()
    if remove_bundle(destination):
        typer.echo(f"Removed {destination}")
    else:
        typer.echo("Nothing to remove.")


@service_app.command("uninstall")
def service_uninstall() -> None:
    """Stop the agent and remove it from login items."""
    LaunchdService().uninstall()
    typer.echo("Agent removed.")
