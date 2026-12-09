"""Work out how far setup has really got. It is derived each time, never stored."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from eventsync.sinks.google.auth import TokenState


class SetupStep(Enum):
    CONFIG = "config"
    CREDENTIALS = "credentials"
    CONNECT = "connect"
    FIRST_SYNC = "first_sync"
    BACKGROUND = "background"


@dataclass(frozen=True, slots=True)
class SetupState:
    has_config: bool
    has_credentials: bool
    token: TokenState
    has_synced: bool
    agent_installed: bool

    def done(self, step: SetupStep) -> bool:
        match step:
            case SetupStep.CONFIG:
                return self.has_config
            case SetupStep.CREDENTIALS:
                return self.has_credentials
            case SetupStep.CONNECT:
                return self.token is TokenState.PRESENT
            case SetupStep.FIRST_SYNC:
                return self.has_synced
            case SetupStep.BACKGROUND:
                return self.agent_installed

    def done_connect(self) -> bool:
        return self.done(SetupStep.CONNECT)

    @property
    def next_step(self) -> SetupStep | None:
        return next((step for step in SetupStep if not self.done(step)), None)

    @property
    def complete(self) -> bool:
        return self.next_step is None
