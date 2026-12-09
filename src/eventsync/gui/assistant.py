"""The Setup Assistant: from nothing to a working sync, one short step at a time.

Each step reads the real state when shown, so reopening the assistant simply finds finished
steps finished. No progress is stored.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from eventsync.config import FilterConfig, SourceConfig
from eventsync.control.console import GOOGLE_CALENDAR_URL, CancelledError, Console
from eventsync.control.format import plural
from eventsync.control.settings import ConfigConflictError
from eventsync.domain.errors import ConfigError, EventSyncError
from eventsync.gui import theme
from eventsync.gui.controller import TRY_A_FEW_LIMIT, AppController, RunResult
from eventsync.gui.filter_editor import FilterEditor, make_evaluator
from eventsync.gui.pages.run import report_summary
from eventsync.gui.tasks import Task
from eventsync.gui.widgets import (
    SymbolLabel,
    button,
    label,
    link_label,
    open_url,
)
from eventsync.sync.service import SyncReport

GOOGLE_PERSONAL_SETUP = "https://console.cloud.google.com/auth/overview/personal"
GOOGLE_CALENDAR_API = "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com"
_STEPS = (
    "Welcome",
    "Site",
    "Credentials",
    "Sign In",
    "What to Add",
    "Try It",
    "Finish",
)


class Step(QWidget):
    """One page. ``ready`` says whether Continue is available."""

    ready_changed = Signal()
    title = ""
    continue_label = "Continue"
    can_skip = False

    def __init__(self, controller: AppController) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.controller = controller
        self.console: Console = controller.console
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(28, 24, 28, 12)
        self.layout_.setSpacing(12)
        self.heading = label(self.title, "PageTitle")
        self.layout_.addWidget(self.heading)

    def entered(self) -> None:
        """Called each time this step appears."""

    def ready(self) -> bool:
        return True

    def commit(self) -> bool:
        """Called on Continue. False keeps the assistant on this step."""
        return True

    def cleanup(self) -> None:
        """Called if the assistant closes. Stop anything running."""


class WelcomeStep(Step):
    title = "Let's add campus events to your calendar"

    def __init__(self, controller: AppController) -> None:
        super().__init__(controller)
        self.layout_.addWidget(
            label(
                "This takes about ten minutes. You'll need a Google account and a web browser.",
                "Body",
            )
        )
        tokens = theme.tokens()
        for symbol, heading, text in (
            ("calendar.badge.plus", "What will happen",
             "Events appear in a separate calendar that you can hide with one click."),
            ("bell.slash", "It stays quiet",
             "Added events show you as free, set no alerts and notify nobody."),
            ("hand.raised", "You stay in charge",
             "Delete an event and it stays deleted. You'll see a preview before anything is "
             "added, and try a few events first."),
            ("lock", "It's private",
             "Your Google sign-in stays on this Mac. eventsync sends your data nowhere else."),
        ):  # fmt: skip
            row = QHBoxLayout()
            row.setSpacing(12)
            row.addWidget(SymbolLabel(symbol, tokens.blue, size=24), 0, Qt.AlignmentFlag.AlignTop)
            text_layout = QVBoxLayout()
            text_layout.setSpacing(1)
            text_layout.addWidget(label(heading, "SectionTitle"))
            text_layout.addWidget(label(text, "Secondary"))
            row.addLayout(text_layout, 1)
            self.layout_.addLayout(row)
        self.layout_.addStretch(1)


class SiteStep(Step):
    title = "Where should events come from?"

    def __init__(self, controller: AppController) -> None:
        super().__init__(controller)
        self.layout_.addWidget(
            label(
                "UC Berkeley's events are filled in for you. You can add more sites later.",
                "Secondary",
            )
        )
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.calendar_name = QLineEdit("UC Berkeley Events")
        self.calendar_name.setAccessibleName("Calendar name")
        self.url = QLineEdit("https://events.berkeley.edu")
        self.url.setAccessibleName("Website address")
        form.addRow("Website:", self.url)
        form.addRow("Calendar name:", self.calendar_name)
        self.layout_.addLayout(form)
        self.error = label("", "Error")
        self.error.hide()
        self.layout_.addWidget(self.error)
        self.layout_.addStretch(1)
        self.calendar_name.textChanged.connect(lambda _t: self.ready_changed.emit())
        self.url.textChanged.connect(lambda _t: self.ready_changed.emit())

    def entered(self) -> None:
        source = self._first_source()
        if source is not None:
            self.calendar_name.setText(source.calendar_name or source.calendar_id or "")
            self.url.setText(str(source.options.get("base_url", self.url.text())))

    def _first_source(self) -> SourceConfig | None:
        try:
            sources = self.console.load_settings().config.sources
        except ConfigError:
            return None
        return sources[0] if sources else None

    def ready(self) -> bool:
        return bool(self.calendar_name.text().strip() and self.url.text().strip())

    def commit(self) -> bool:
        settings = self.console.settings
        try:
            loaded = settings.load() if settings.exists else settings.create()
            sources = loaded.config.sources
            name = self.calendar_name.text().strip()
            url = self.url.text().strip()
            if sources:
                current = sources[0]
                updates: dict[str, Any] = {"options": {**current.options, "base_url": url}}
                # A person using an existing calendar keeps it. The field then shows its ID.
                if current.calendar_id is None:
                    updates["calendar_name"] = name
                changed = current.model_copy(update=updates)
                self._check(changed)
                settings.save_source(changed, stamp=loaded.stamp)
            else:
                source = SourceConfig(
                    id="berkeley",
                    type="livewhale",
                    calendar_name=name,
                    options={"base_url": url},
                )
                self._check(source)
                settings.add_source(source, stamp=loaded.stamp)
        except (ConfigError, ConfigConflictError, ValueError, OSError) as exc:
            self.error.setText(str(exc))
            self.error.show()
            return False
        self.error.hide()
        return True

    def _check(self, source: SourceConfig) -> None:
        problem = self.console.validate_site_options(source)
        if problem:
            raise ConfigError(f"That website address can't be used: {problem}")


class CredentialsStep(Step):
    title = "Create your Google credentials"

    def __init__(self, controller: AppController) -> None:
        super().__init__(controller)
        self.layout_.addWidget(
            label(
                "Google has each person create their own credentials. It's free, and these "
                "steps take about five minutes.",
                "Secondary",
            )
        )
        self.layout_.addWidget(
            link_label(
                "<ol style='margin-left:-20px'>"
                f"<li>Open the <a href='{GOOGLE_PERSONAL_SETUP}'>Personal mode setup page</a>, "
                "signed in as the account whose calendar you want filled.</li>"
                "<li>Accept the suggested project. Personal mode has no weekly sign-in expiry.</li>"
                "<li>Set the application type to <b>Desktop app</b>, then create the client.</li>"
                "<li>Download the JSON credentials file.</li>"
                f"<li>Open the <a href='{GOOGLE_CALENDAR_API}'>Google Calendar API page</a> "
                "and click <b>Enable</b>.</li>"
                "<li>Choose the file you downloaded, below.</li>"
                "</ol>"
            )
        )
        self.layout_.addWidget(
            label(
                "Google's pages change often, so the wording may differ. If Personal mode isn't "
                "available, docs/setup-google.md describes the alternative.",
                "Secondary",
            )
        )
        chooser = QHBoxLayout()
        self.status_symbol = SymbolLabel("doc", theme.tokens().secondary)
        self.status = label("No file chosen yet.", "Body")
        self.choose_button = button("Choose File…", self.choose)
        chooser.addWidget(self.status_symbol)
        chooser.addWidget(self.status, 1)
        chooser.addWidget(self.choose_button)
        self.layout_.addLayout(chooser)
        self.layout_.addStretch(1)

    def entered(self) -> None:
        self._show_state()

    def ready(self) -> bool:
        return self.console.credentials_problem() is None

    def _show_state(self, error: str | None = None) -> None:
        tokens = theme.tokens()
        if error:
            self.status_symbol.set_symbol("xmark.circle.fill", tokens.red, description="Problem")
            self.status.setText(error)
        elif self.ready():
            self.status_symbol.set_symbol("checkmark.circle.fill", tokens.green, description="Done")
            self.status.setText("Credentials are in place.")
            self.choose_button.setText("Replace…")
        else:
            self.status_symbol.set_symbol("doc", tokens.secondary)
            self.status.setText("No file chosen yet.")
        self.ready_changed.emit()

    def choose(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "Choose Your Credentials File",
            str(Path.home() / "Downloads"),
            "JSON files (*.json)",
        )
        if path:
            self.use_file(Path(path))

    def use_file(self, path: Path) -> None:
        try:
            self.console.install_credentials(path)
        except (ConfigError, OSError) as exc:
            self._show_state(str(exc))
            return
        self._show_state()


class SignInStep(Step):
    title = "Sign in with Google"

    def __init__(self, controller: AppController) -> None:
        super().__init__(controller)
        self._task: Task | None = None
        self.layout_.addWidget(
            label(
                "Your browser opens to ask for permission. eventsync asks only to create "
                "calendars and manage what it created, so it can't see your other calendars.",
                "Body",
            )
        )
        self.layout_.addWidget(
            label(
                "If you used Personal mode you won't see a warning. Otherwise Google may say it "
                "hasn't verified the app: that's the app you just made. Choose \"Advanced\", "
                "then continue.",
                "Secondary",
            )
        )
        row = QHBoxLayout()
        self.status_symbol = SymbolLabel("person.crop.circle", theme.tokens().secondary)
        self.status = label("Not signed in yet.", "Body")
        self.connect_button = button("Sign In with Google…", self.connect_google, primary=True)
        self.cancel_button = button("Cancel Sign-In", self.cancel)
        self.cancel_button.hide()
        row.addWidget(self.status_symbol)
        row.addWidget(self.status, 1)
        row.addWidget(self.connect_button)
        row.addWidget(self.cancel_button)
        self.layout_.addLayout(row)
        self.layout_.addStretch(1)

    def entered(self) -> None:
        self._show_state()

    def ready(self) -> bool:
        return self.console.setup_state().done_connect() and self._task is None

    def _show_state(self, error: str | None = None) -> None:
        tokens = theme.tokens()
        if error:
            self.status_symbol.set_symbol("xmark.circle.fill", tokens.red, description="Problem")
            self.status.setText(error)
        elif self.console.setup_state().done_connect():
            self.status_symbol.set_symbol("checkmark.circle.fill", tokens.green, description="Done")
            self.status.setText("Signed in.")
            self.connect_button.setText("Sign In Again…")
        else:
            self.status_symbol.set_symbol("person.crop.circle", tokens.secondary)
            self.status.setText("Not signed in yet.")
        self.ready_changed.emit()

    def connect_google(self) -> None:
        if self._task is not None:
            return
        self.status_symbol.set_symbol("globe", theme.tokens().blue)
        self.status.setText("Waiting for you to approve in your browser…")
        self.connect_button.hide()
        self.cancel_button.show()

        def work(task: Task) -> None:
            self.console.connect_google(should_stop=task.should_stop)

        def failed(error: Exception) -> None:
            if isinstance(error, CancelledError):
                self._show_state()
            elif isinstance(error, EventSyncError | OSError):
                self._show_state(str(error))
            else:
                raise error

        def finished() -> None:
            task, self._task = self._task, None
            if task is not None:
                task.deleteLater()
            self.cancel_button.hide()
            self.connect_button.show()
            self.ready_changed.emit()

        self._task = Task(
            work,
            on_done=lambda _result: self._show_state(),
            on_error=failed,
            on_finished=finished,
            parent=self,
        )
        self._task.start()
        self.ready_changed.emit()

    def cancel(self) -> None:
        if self._task is not None:
            self._task.stop()

    def cleanup(self) -> None:
        self.cancel()


class ChooseStep(Step):
    title = "Choose what to add"

    def __init__(self, controller: AppController) -> None:
        super().__init__(controller)
        self._task: Task | None = None
        self._stamp: str | None = None
        self._source: SourceConfig | None = None
        self.layout_.addWidget(
            label(
                "The real list of events is shown below. The site also lists building hours "
                "and team practices, which you may not want. Select values on the left, then "
                "choose Never or Only These.",
                "Secondary",
            )
        )
        self.editor_holder = QVBoxLayout()
        self.layout_.addLayout(self.editor_holder, 1)
        self.editor: FilterEditor | None = None
        self.error = label("", "Error")
        self.error.hide()
        self.layout_.addWidget(self.error)

    def entered(self) -> None:
        try:
            loaded = self.console.load_settings()
        except ConfigError as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        self._stamp = loaded.stamp
        previous = self._source
        self._source = loaded.config.sources[0] if loaded.config.sources else None
        if self._source is None:
            return
        if self.editor is None:
            self.editor = FilterEditor(self._source.filter)
            self.editor.load_button.clicked.connect(lambda _c=False: self.load())
            self.editor.changed.connect(self.ready_changed.emit)
            self.editor_holder.addWidget(self.editor)
            self.load()
        elif previous is not None and previous.options != self._source.options:
            # They went back and pointed at a different website, so the list is out of date.
            self.load()

    def load(self) -> None:
        if self._task is not None or self._source is None or self.editor is None:
            return
        source = self._source
        editor = self.editor
        console = self.console
        editor.set_loading(True)

        def work(task: Task) -> tuple[SyncReport, dict[str, Any]]:
            report = console.preview(source.id, should_stop=task.should_stop)
            return report, console.records_for_preview(source.id)

        def done(result: tuple[SyncReport, dict[str, Any]]) -> None:
            report, records = result
            editor.set_loading(False)
            editor.set_snapshot(
                report.snapshot,
                make_evaluator(report.snapshot, records, source, console.filter_preview),
            )

        def finished() -> None:
            task, self._task = self._task, None
            if task is not None:
                task.deleteLater()

        self._task = Task(
            work,
            on_done=done,
            on_error=lambda error: editor.set_loading(False, str(error)),
            on_finished=finished,
            parent=self,
        )
        self._task.start()

    def ready(self) -> bool:
        return self.editor is not None and self.editor.is_valid()

    def commit(self) -> bool:
        if self.editor is None or self._source is None or self._stamp is None:
            return True
        rules: FilterConfig = self.editor.rules()
        if rules == self._source.filter:
            return True
        try:
            self.console.settings.save_source(
                self._source.model_copy(update={"filter": rules}), stamp=self._stamp
            )
        except (ConfigError, ConfigConflictError, OSError) as exc:
            self.error.setText(str(exc))
            self.error.show()
            return False
        return True

    def cleanup(self) -> None:
        if self._task is not None:
            self._task.stop()


class TryStep(Step):
    title = "Try a few events"
    can_skip = True

    def __init__(self, controller: AppController) -> None:
        super().__init__(controller)
        self._succeeded = False
        self._waiting = False
        self.layout_.addWidget(
            label(
                f"This adds the next {TRY_A_FEW_LIMIT} events, so you can check how they look "
                "in Google Calendar before adding the rest. They're easy to delete.",
                "Body",
            )
        )
        row = QHBoxLayout()
        self.status_symbol = SymbolLabel("calendar.badge.plus", theme.tokens().secondary)
        self.status = label("Nothing added yet.", "Body")
        self.detail = label("", "Secondary")
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.status)
        text.addWidget(self.detail)
        self.try_button = button(f"Add {TRY_A_FEW_LIMIT} Events", self.run_try, primary=True)
        row.addWidget(self.status_symbol)
        row.addLayout(text, 1)
        row.addWidget(self.try_button)
        self.layout_.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("Adding events")
        self.progress.hide()
        self.layout_.addWidget(self.progress)
        self.open_calendar = button("Open Google Calendar", lambda: open_url(GOOGLE_CALENDAR_URL))
        self.open_calendar.hide()
        self.layout_.addWidget(self.open_calendar, 0, Qt.AlignmentFlag.AlignLeft)
        self.layout_.addStretch(1)
        controller.run_finished.connect(self._finished)

    def entered(self) -> None:
        self._succeeded = self._succeeded or self.console.setup_state().has_synced
        self.ready_changed.emit()

    def ready(self) -> bool:
        return self._succeeded

    def run_try(self) -> None:
        try:
            sources = self.console.load_settings().config.sources
        except ConfigError as exc:
            self.status.setText(str(exc))
            return
        if not sources:
            return
        if self.controller.start_sync(sources[0].id, limit=TRY_A_FEW_LIMIT):
            self._waiting = True
            self.try_button.setEnabled(False)
            self.progress.show()
            self.status.setText("Adding events…")
            self.detail.setText("Reading the website first, which can take a minute.")

    def _finished(self, result: RunResult) -> None:
        if not self._waiting:
            return  # Some other run, such as one started from the menu bar.
        self._waiting = False
        tokens = theme.tokens()
        self.progress.hide()
        self.try_button.setEnabled(True)
        title, detail = report_summary(result)
        if result.error or result.busy:
            self.status_symbol.set_symbol("xmark.circle.fill", tokens.red, description="Problem")
            self.status.setText(title)
            self.detail.setText(detail)
            return
        self._succeeded = True
        self.status_symbol.set_symbol("checkmark.circle.fill", tokens.green, description="Done")
        created = result.report.created if result.report else 0
        self.status.setText(f"Added {plural(created, 'event')}.")
        self.detail.setText("Check that they look right, then continue.")
        self.open_calendar.show()
        self.try_button.setText("Add Another Few")
        self.ready_changed.emit()


class FinishStep(Step):
    title = "Keep it up to date"
    continue_label = "Turn On Background Sync"
    can_skip = True

    def __init__(self, controller: AppController, *, on_start_agent: Callable[[], bool]) -> None:
        super().__init__(controller)
        self._start_agent = on_start_agent
        self.body_text = label("", "Body")
        self.layout_.addWidget(self.body_text)
        self.layout_.addWidget(
            label(
                "It runs quietly and tells you only if something goes wrong. You can pause it or "
                "turn it off at any time. The first full sync adds events a couple each second, "
                "so it takes a few minutes.",
                "Secondary",
            )
        )
        self.layout_.addStretch(1)

    def entered(self) -> None:
        self.body_text.setText(
            "eventsync can check for new events on its own, even when this app is closed and "
            "after a restart. Most people turn this on."
        )

    def commit(self) -> bool:
        return self._start_agent()


class SetupAssistant(QDialog):
    """Finished (accepted), or closed for now. Either way nothing is lost."""

    def __init__(
        self,
        controller: AppController,
        *,
        on_start_agent: Callable[[], bool],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle("eventsync Setup")
        self.setObjectName("Assistant")
        self.setMinimumSize(880, 620)
        self.resize(880, 620)
        self.setStyleSheet(theme.style_sheet())
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        steps_panel = QWidget()
        steps_panel.setObjectName("AssistantSteps")
        steps_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        steps_panel.setFixedWidth(170)
        steps_layout = QVBoxLayout(steps_panel)
        steps_layout.setContentsMargins(20, 28, 12, 20)
        steps_layout.setSpacing(12)
        self.step_labels = [label(name, "StepOther", wrap=False) for name in _STEPS]
        for widget in self.step_labels:
            steps_layout.addWidget(widget)
        steps_layout.addStretch(1)
        outer.addWidget(steps_panel)

        right = QVBoxLayout()
        right.setSpacing(0)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        self.steps: list[Step] = [
            WelcomeStep(controller),
            SiteStep(controller),
            CredentialsStep(controller),
            SignInStep(controller),
            ChooseStep(controller),
            TryStep(controller),
            FinishStep(controller, on_start_agent=on_start_agent),
        ]
        for step in self.steps:
            self.stack.addWidget(step)
            step.ready_changed.connect(self._update_buttons)

        footer = QHBoxLayout()
        footer.setContentsMargins(28, 8, 28, 20)
        footer.setSpacing(8)
        self.later_button = button("Finish Later", self.reject)
        self.back_button = button("Go Back", self.go_back)
        self.skip_button = button("Skip", self.skip)
        self.continue_button: QPushButton = button("Continue", self.go_on, primary=True)
        footer.addWidget(self.later_button)
        footer.addStretch(1)
        footer.addWidget(self.back_button)
        footer.addWidget(self.skip_button)
        footer.addWidget(self.continue_button)
        right.addLayout(footer)
        outer.addLayout(right, 1)
        self._go_to(0)

    @property
    def index(self) -> int:
        return self.stack.currentIndex()

    @property
    def current(self) -> Step:
        return self.steps[self.index]

    def _go_to(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for position, widget in enumerate(self.step_labels):
            widget.setObjectName("StepCurrent" if position == index else "StepOther")
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        self.current.entered()
        self._update_buttons()

    def _update_buttons(self) -> None:
        step = self.current
        self.continue_button.setText(step.continue_label)
        self.continue_button.setEnabled(step.ready())
        self.back_button.setEnabled(self.index > 0)
        self.skip_button.setVisible(step.can_skip)

    def go_on(self) -> None:
        if not self.current.ready() or not self.current.commit():
            return
        self.advance()

    def skip(self) -> None:
        self.advance()

    def advance(self) -> None:
        if self.index + 1 < len(self.steps):
            self._go_to(self.index + 1)
        else:
            self.controller.update_preferences(assistant_finished=True)
            self.accept()

    def go_back(self) -> None:
        if self.index > 0:
            self._go_to(self.index - 1)

    def done(self, result: int) -> None:
        for step in self.steps:
            step.cleanup()
        super().done(result)
