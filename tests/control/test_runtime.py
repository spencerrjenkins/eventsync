"""The files shared by the app and the agent: atomic, and harmless if damaged."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

import pytest

from eventsync.daemon import runtime
from eventsync.daemon.runtime import (
    AgentStatus,
    ControlFile,
    JobStatus,
    StatusFile,
    StatusPublisher,
    process_is_alive,
)
from eventsync.support.files import write_atomically
from eventsync.sync.service import SyncPhase, SyncProgress
from tests.fakes import FakeClock


class TestControl:
    def test_nothing_saved_means_not_paused(self, tmp_path: Path, clock: FakeClock) -> None:
        assert not ControlFile(tmp_path / "c.json").read().is_paused(clock.now())

    def test_corrupt_means_not_paused(self, tmp_path: Path, clock: FakeClock) -> None:
        path = tmp_path / "c.json"
        path.write_text("{not json")
        assert not ControlFile(path).read().is_paused(clock.now())

    def test_a_timed_pause_ends_by_itself(self, tmp_path: Path, clock: FakeClock) -> None:
        control = ControlFile(tmp_path / "c.json")
        until = clock.now() + timedelta(hours=1)
        control.pause(until)
        assert control.read().is_paused(clock.now())
        assert not control.read().is_paused(until)

    def test_an_indefinite_pause_lasts_until_resumed(
        self, tmp_path: Path, clock: FakeClock
    ) -> None:
        control = ControlFile(tmp_path / "c.json")
        control.pause(None)
        assert control.read().is_paused(clock.now() + timedelta(days=9999))
        control.resume()
        assert not control.read().is_paused(clock.now())

    def test_a_stop_request_does_not_disturb_a_pause(
        self, tmp_path: Path, clock: FakeClock
    ) -> None:
        control = ControlFile(tmp_path / "c.json")
        control.pause(None)
        control.request_stop(clock.now())
        assert control.read().paused_indefinitely
        assert control.read().stop_requested_at == clock.now()


class TestStatus:
    def test_round_trip(self, tmp_path: Path, clock: FakeClock) -> None:
        status_file = StatusFile(tmp_path / "s.json")
        status = AgentStatus(
            pid=os.getpid(),
            started_at=clock.now(),
            updated_at=clock.now(),
            jobs=(JobStatus(source_id="a", next_due=clock.now()),),
        )
        status_file.write(status)
        assert status_file.read() == status
        assert status_file.read_live() == status

    def test_a_dead_process_is_not_reported_as_running(
        self, tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        status_file = StatusFile(tmp_path / "s.json")
        status_file.write(AgentStatus(pid=123, started_at=clock.now(), updated_at=clock.now()))
        monkeypatch.setattr(runtime, "process_is_alive", lambda _pid: False)
        assert status_file.read_live() is None

    def test_corrupt_is_no_information(self, tmp_path: Path) -> None:
        path = tmp_path / "s.json"
        path.write_text('{"pid": "nonsense"')
        assert StatusFile(path).read() is None

    def test_process_is_alive(self) -> None:
        assert process_is_alive(os.getpid())
        assert not process_is_alive(2**22 + 12345)
        assert not process_is_alive(2**70)


class TestPublisher:
    def make(self, tmp_path: Path, clock: FakeClock) -> tuple[StatusPublisher, StatusFile]:
        status_file = StatusFile(tmp_path / "s.json")
        return StatusPublisher(status_file, clock, pid=1), status_file

    def test_progress_reaches_the_file_and_is_cleared_at_the_end(
        self, tmp_path: Path, clock: FakeClock
    ) -> None:
        publisher, status_file = self.make(tmp_path, clock)
        publisher.begin("a")
        publisher.progress(SyncProgress(SyncPhase.WRITING, 1, 10, "One"))
        status = status_file.read()
        assert status is not None and status.active is not None
        assert (status.active.done, status.active.total, status.active.title) == (1, 10, "One")
        publisher.end()
        status = status_file.read()
        assert status is not None and status.active is None

    def test_rapid_progress_is_throttled(self, tmp_path: Path, clock: FakeClock) -> None:
        publisher, status_file = self.make(tmp_path, clock)
        publisher.begin("a")
        publisher.progress(SyncProgress(SyncPhase.WRITING, 1, 10))
        publisher.progress(SyncProgress(SyncPhase.WRITING, 2, 10))
        status = status_file.read()
        assert status is not None and status.active is not None
        assert status.active.done == 1
        clock.sleep(1.0)
        publisher.progress(SyncProgress(SyncPhase.WRITING, 3, 10))
        status = status_file.read()
        assert status is not None and status.active is not None
        assert status.active.done == 3

    def test_a_write_failure_never_reaches_the_sync(
        self, tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        publisher, _ = self.make(tmp_path, clock)

        def fail(*_args: object, **_kwargs: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(runtime, "write_atomically", fail)
        publisher.begin("a")
        publisher.progress(SyncProgress(SyncPhase.READING))
        publisher.end()

    def test_progress_outside_a_sync_is_ignored(self, tmp_path: Path, clock: FakeClock) -> None:
        publisher, status_file = self.make(tmp_path, clock)
        publisher.progress(SyncProgress(SyncPhase.READING))
        assert status_file.read() is None

    def test_clear_removes_the_file(self, tmp_path: Path, clock: FakeClock) -> None:
        publisher, status_file = self.make(tmp_path, clock)
        publisher.publish()
        publisher.clear()
        assert status_file.read() is None


class TestAtomicWrite:
    def test_a_failure_keeps_the_old_content_and_leaves_no_debris(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "f.json"
        path.write_text("old")

        def fail(_fd: int) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(os, "fsync", fail)
        with pytest.raises(OSError, match="disk full"):
            write_atomically(path, "new")
        assert path.read_text() == "old"
        assert [p.name for p in tmp_path.iterdir()] == ["f.json"]
