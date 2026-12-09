from __future__ import annotations

import gc
import threading
from typing import Any

from PySide6.QtCore import QObject
from pytestqt.qtbot import QtBot

from eventsync.gui.collector import MainThreadCollector
from eventsync.gui.tasks import Task


def test_results_arrive_on_the_interface_thread(qtbot: QtBot) -> None:
    main = threading.current_thread()
    seen: dict[str, Any] = {}

    def work(_task: Task) -> int:
        seen["worker"] = threading.current_thread()
        return 7

    def done(result: int) -> None:
        seen["result"] = result
        seen["callback"] = threading.current_thread()

    task = Task(work, on_done=done)
    task.start()
    qtbot.waitUntil(lambda: "result" in seen)
    assert seen["result"] == 7
    assert seen["worker"] is not main
    assert seen["callback"] is main


def test_errors_arrive_on_the_interface_thread_and_finish_still_runs(qtbot: QtBot) -> None:
    main = threading.current_thread()
    seen: dict[str, Any] = {}

    def work(_task: Task) -> None:
        raise ValueError("boom")

    def failed(error: Exception) -> None:
        seen["error"] = error
        seen["thread"] = threading.current_thread()

    task = Task(work, on_error=failed, on_finished=lambda: seen.setdefault("finished", True))
    task.start()
    qtbot.waitUntil(lambda: "finished" in seen)
    assert isinstance(seen["error"], ValueError)
    assert seen["thread"] is main


def test_progress_arrives_on_the_interface_thread_in_order(qtbot: QtBot) -> None:
    main = threading.current_thread()
    updates: list[int] = []
    threads: set[threading.Thread] = set()
    finished: list[bool] = []

    def work(task: Task) -> None:
        for number in range(5):
            task.progress(number)

    def progress(number: int) -> None:
        updates.append(number)
        threads.add(threading.current_thread())

    Task(work, on_progress=progress, on_finished=lambda: finished.append(True)).start()
    qtbot.waitUntil(lambda: bool(finished))
    assert updates == [0, 1, 2, 3, 4]
    assert threads == {main}


def test_a_question_waits_for_the_interface_thread_to_answer(qtbot: QtBot) -> None:
    answers: list[bool] = []

    def work(task: Task) -> None:
        answers.append(task.ask("really?"))

    Task(work, on_question=lambda question: question == "really?").start()
    qtbot.waitUntil(lambda: bool(answers))
    assert answers == [True]


def test_stopping_ends_a_question_with_no_answer(qtbot: QtBot) -> None:
    answers: list[bool] = []
    release = threading.Event()

    def work(task: Task) -> None:
        release.set()
        answers.append(task.ask("really?"))

    def never_answered(_question: object) -> bool:
        task.stop()
        return True

    task = Task(work, on_question=never_answered)
    task._answer.wait = lambda _timeout=None: False  # type: ignore[method-assign,assignment]
    task.start()
    qtbot.waitUntil(lambda: bool(answers))
    assert answers == [False]


def test_stop_is_visible_to_the_work(qtbot: QtBot) -> None:
    results: list[str] = []
    started = threading.Event()

    def work(task: Task) -> str:
        started.set()
        while not task.should_stop():
            threading.Event().wait(0.01)
        return "stopped"

    task = Task(work, on_done=results.append)
    task.start()
    started.wait(2)
    assert task.is_running()
    task.stop()
    qtbot.waitUntil(lambda: bool(results))
    assert task.wait(1)


def test_an_unreferenced_task_lives_until_it_ends_and_is_then_released(qtbot: QtBot) -> None:
    results: list[int] = []
    release = threading.Event()

    def work(_task: Task) -> int:
        release.wait(5)
        return 1

    Task(work, on_done=results.append).start()
    gc.collect()
    assert len(Task._alive) == 1
    thread = next(iter(Task._alive))._thread
    release.set()
    qtbot.waitUntil(lambda: bool(results))
    qtbot.waitUntil(lambda: not Task._alive)
    assert thread is not None
    assert not thread.is_alive()


def test_a_failing_callback_still_releases_the_task(qtbot: QtBot) -> None:
    finished: list[bool] = []

    def done(_result: object) -> None:
        finished.append(True)
        raise RuntimeError("callback failed")

    with qtbot.captureExceptions() as exceptions:
        Task(lambda _task: 1, on_done=done).start()
        qtbot.waitUntil(lambda: not Task._alive)
    assert finished
    assert len(exceptions) == 1


class TestCollector:
    def test_automatic_collection_is_off_while_the_app_runs(self) -> None:
        assert not gc.isenabled()

    def test_a_worker_thread_never_destroys_interface_objects(self, qtbot: QtBot) -> None:
        """Regression: allocating on a worker thread could collect a closed window there."""
        destroyed_on: list[threading.Thread] = []

        class Trash(QObject):
            def __del__(self) -> None:
                destroyed_on.append(threading.current_thread())

        def make_garbage() -> None:
            trash = Trash()
            trash.cycle = trash  # type: ignore[attr-defined]

        make_garbage()
        finished: list[bool] = []

        def allocate(_task: Task) -> None:
            for _ in range(50_000):
                _keep: list[object] = [[], {}]

        Task(allocate, on_finished=lambda: finished.append(True)).start()
        qtbot.waitUntil(lambda: bool(finished), timeout=10_000)
        assert destroyed_on == []
        gc.collect()
        assert destroyed_on == [threading.current_thread()]

    def test_collects_once_the_threshold_is_passed(self, qtbot: QtBot) -> None:
        collector = MainThreadCollector()
        counts = gc.get_threshold()
        gc.collect()
        before = gc.get_stats()[0]["collections"]
        keep: list[list[object]] = [[] for _ in range(counts[0] + 10)]
        collector.collect_if_due()
        assert gc.get_stats()[0]["collections"] > before
        assert keep

    def test_nothing_to_do_means_no_collection(self, qtbot: QtBot) -> None:
        collector = MainThreadCollector()
        gc.collect()
        stats = [generation["collections"] for generation in gc.get_stats()]
        collector.collect_if_due()
        assert [generation["collections"] for generation in gc.get_stats()] == stats

    def test_stopping_restores_automatic_collection(self, qtbot: QtBot) -> None:
        collector = MainThreadCollector()
        collector.start()
        collector.stop()
        assert gc.isenabled()
        gc.disable()
