"""Wire format of the LiveWhale JSON API, as actually observed (see DESIGN section 2)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Row(BaseModel):
    """One row of the feed. Multi-day events produce one row per day."""

    # coerce_numbers_to_str: free-text fields such as cost arrive as 80 or as "Free".
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)

    id: int
    title: str
    date_ts: int
    timezone: str
    url: str | None = None
    date2_ts: int | None = None
    is_all_day: bool = False
    is_canceled: bool = False
    repeats: str | None = None
    repeats_start: str | None = None
    repeats_end: str | None = None
    location: str | None = None
    location_title: str | None = None
    group_title: str | None = None
    event_types: list[str] = Field(default_factory=list)
    event_types_audience: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    summary: str | None = None
    description: str | None = None
    cost: str | None = None
    online_type: str | None = None
    online_url: str | None = None
    online_button_label: str | None = None
    online_instructions: str | None = None

    @field_validator("is_all_day", "is_canceled", mode="before")
    @classmethod
    def _loose_bool(cls, value: Any) -> bool:
        # The feed uses 1, None and False interchangeably.
        return bool(value)

    @field_validator("event_types", "event_types_audience", "tags", mode="before")
    @classmethod
    def _null_list(cls, value: Any) -> Any:
        # Empty lists arrive as null, and "NULL" appears as a literal value.
        return [v for v in value if v != "NULL"] if value else []


class Meta(BaseModel):
    model_config = ConfigDict(extra="ignore")

    total_pages: int | None = None


class Envelope(BaseModel):
    """Response wrapper. Rows stay raw so one bad row cannot reject a whole page."""

    model_config = ConfigDict(extra="ignore")

    meta: Meta = Field(default_factory=Meta)
    data: list[dict[str, Any]] | None = None
    errors: Any = None
