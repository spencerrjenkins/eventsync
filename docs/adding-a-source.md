# Adding a new website

A source's only job is to turn a website into a list of `Event` objects. Scheduling, state, change
detection, retries and Google Calendar are handled for you. No code outside your own module has to
change.

**First, check whether you need any code.** Sites built on LiveWhale only need a config entry:

```toml
[[sources]]
id = "another-campus"
type = "livewhale"
calendar_name = "Another Campus Events"

[sources.options]
base_url = "https://calendar.example.edu"
```

Otherwise, look for structured data before considering scraping. Check for a documented API, a JSON
or iCal feed, then `schema.org/Event` metadata in the page. Check the site's terms and `robots.txt`
as well.

## 1. Write the source

Create `src/eventsync/sources/example/plugin.py`:

```python
from datetime import datetime

from pydantic import BaseModel, ConfigDict, HttpUrl

from eventsync.domain.models import Event, SourceSnapshot, Timed, TimeWindow
from eventsync.sources.registry import SourceContext, SourcePlugin
from eventsync.support.http import HttpClient


class ExampleOptions(BaseModel):
    """Validates [sources.options] in the config file."""

    model_config = ConfigDict(extra="forbid")
    base_url: HttpUrl


class ExampleSource:
    def __init__(self, source_id: str, http: HttpClient, base_url: str) -> None:
        self._id = source_id
        self._http = http
        self._base_url = base_url.rstrip("/")

    @property
    def id(self) -> str:
        return self._id

    def fetch(self, window: TimeWindow) -> SourceSnapshot:
        response = self._http.get(f"{self._base_url}/events.json")
        events = [self._to_event(item) for item in response.json()]
        return SourceSnapshot(self._id, tuple(events))

    def _to_event(self, item: dict) -> Event:
        return Event(
            source=self._id,
            key=str(item["id"]),
            title=item["name"],
            schedule=Timed(
                datetime.fromisoformat(item["start"]),
                datetime.fromisoformat(item["end"]),
                "America/New_York",
            ),
            url=item["url"],
            facets={"category": frozenset(item["categories"])},
        )


PLUGIN = SourcePlugin(
    options_model=ExampleOptions,
    build=lambda options, ctx: ExampleSource(ctx.source_id, ctx.http, str(options.base_url)),
)
```

`ctx.http` already paces requests, retries, and identifies the program. Use it rather than making
your own client. `eventsync.support.text` has helpers for cleaning up HTML.

## 2. Register it

In `pyproject.toml`, then run `uv sync`:

```toml
[project.entry-points."eventsync.sources"]
example = "eventsync.sources.example.plugin:PLUGIN"
```

Plugins can also live in a separate package that declares the same entry point.

## 3. Get these rules right

These are what the sync core relies on.

**`key` must survive edits.** Use the site's own event ID. If you derive it from the title or date,
every edit will look like a removal plus a new event. If the site has no IDs, use its event page URL.

**Never return out-of-date data.** Every event you return can overwrite a calendar entry. If a
response is stale, leave its events out and set `complete=False`.

**`complete` must be honest.** `complete=True` promises that an event not in the list is really gone.
If you skipped a malformed item, hit a limit, or got partial data, set `complete=False` and add a
warning. That is what stops a bad fetch from deleting calendar entries. Raise `SourceError` if
nothing usable came back.

**Output must be deterministic.** Don't include anything that changes between fetches, such as "3
days away" or a tracking parameter in a URL. Any change to a visible field causes a calendar write.

## 4. Test it

Save a real response as a fixture, and subclass the contract tests:

```python
from tests.contract.source_contract import EventSourceContract

class TestExampleContract(EventSourceContract):
    def make_source(self):
        return ExampleSource("example", http_serving_your_fixture, "https://example.org")
```

See `tests/contract/test_sources.py` for how to serve a fixture through `httpx.MockTransport`.

## 5. Try it against the real site

```sh
eventsync sync --dry-run --source example
```

**Read the output critically.** On this project, a dry run found two bugs that fixtures alone did
not, because the live data differed from what had been assumed. Check for duplicates, events shown
as many separate entries, wrong times, leftover HTML, and warnings. Also compare a few events
against the site itself.
