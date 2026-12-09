"""Allow ``python -m eventsync``, which is how the launchd agent starts the daemon."""

from eventsync.cli import app

if __name__ == "__main__":
    app()
