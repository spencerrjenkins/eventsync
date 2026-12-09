"""The LiveWhale source: any site on this CMS works by changing ``base_url``."""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from eventsync.domain.models import Event, SourceSnapshot, TimeWindow
from eventsync.sources.livewhale.api import LiveWhaleApi
from eventsync.sources.livewhale.mapper import MapOptions, map_rows
from eventsync.sources.livewhale.schema import Row
from eventsync.sources.registry import SourceContext, SourcePlugin


class LiveWhaleOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: Annotated[
        HttpUrl,
        Field(title="Website address", description="For example, https://events.berkeley.edu"),
    ]
    timezone: Annotated[
        str, Field(title="Time zone", description="The time zone the site lists its events in.")
    ] = "America/Los_Angeles"
    # Tuned against the real site. Available in the config file, but not offered in the app.
    slice_days: Annotated[int, Field(ge=1, le=365, json_schema_extra={"advanced": True})] = 30
    default_duration_minutes: Annotated[int, Field(ge=1, json_schema_extra={"advanced": True})] = 60

    @field_validator("timezone")
    @classmethod
    def _known_time_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            raise ValueError(f"{value!r} isn't a known time zone") from exc
        return value


class LiveWhaleSource:
    def __init__(
        self, source_id: str, api: LiveWhaleApi, options: MapOptions, timezone: str
    ) -> None:
        self._id = source_id
        self._api = api
        self._options = options
        self._zone = ZoneInfo(timezone)

    @property
    def id(self) -> str:
        return self._id

    def fetch(self, window: TimeWindow) -> SourceSnapshot:
        result = self._api.fetch_rows(
            window.start.astimezone(self._zone).date(),
            window.end.astimezone(self._zone).date(),
        )
        problems = list(result.problems)
        if not result.rows:
            # An empty year on a busy site means something is wrong, not that nothing is on.
            problems.append("feed returned no events")

        by_id: defaultdict[int, list[Row]] = defaultdict(list)
        for row in result.rows:
            by_id[row.id].append(row)

        events: list[Event] = []
        for event_id, rows in by_id.items():
            try:
                events.append(map_rows(rows, self._options))
            except (ValueError, KeyError, OverflowError, OSError) as exc:
                # Bad dates or an unknown time zone in one event must not lose the rest.
                problems.append(f"event {event_id} skipped: {exc!r}")

        return SourceSnapshot(
            self._id, tuple(events), complete=not problems, warnings=tuple(problems)
        )


def _build(options: LiveWhaleOptions, context: SourceContext) -> LiveWhaleSource:
    api = LiveWhaleApi(
        context.http, context.clock, str(options.base_url), slice_days=options.slice_days
    )
    map_options = MapOptions(
        source=context.source_id,
        default_duration=timedelta(minutes=options.default_duration_minutes),
    )
    return LiveWhaleSource(context.source_id, api, map_options, options.timezone)


PLUGIN = SourcePlugin(
    options_model=LiveWhaleOptions, build=_build, display_name="LiveWhale calendar site"
)
