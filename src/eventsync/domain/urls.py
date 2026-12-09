"""Deciding which links are safe to follow."""

from __future__ import annotations

from urllib.parse import urlsplit


def is_web_url(url: str | None) -> bool:
    """Whether a link from a website is an ordinary web page.

    Anything else, such as ``file:`` or an application's own scheme, would open something on this
    Mac at the say-so of whoever wrote the listing.
    """
    if not url:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.casefold() in {"http", "https"} and bool(parts.netloc)
