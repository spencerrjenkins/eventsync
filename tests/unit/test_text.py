from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from eventsync.support.text import clean_inline, html_to_text


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        (None, ""),
        ("", ""),
        ("plain", "plain"),
        ("<p>one</p><p>two</p>", "one\n\ntwo"),
        ("a<br/>b", "a\nb"),
        ("<ul><li>x</li><li>y</li></ul>", "- x\n- y"),
        ('<a href="https://e.org/a">site</a>', "site (https://e.org/a)"),
        ('<a href="https://e.org/a">https://e.org/a</a>', "https://e.org/a"),
        ('<a href="mailto:x@e.org">mail</a>', "mail"),
        ("<script>alert(1)</script>ok", "ok"),
        ("<style>p{}</style>ok", "ok"),
        ("caf&eacute; &amp; bar&#160;x", "café & bar x"),
        ("<p>\n  spaced   out\n</p>", "spaced out"),
        ("<p>a</p><p></p><p></p><p>b</p>", "a\n\nb"),
    ],
)
def test_html_to_text(markup: str | None, expected: str) -> None:
    assert html_to_text(markup) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("   ", None),
        ("R&amp;D", "R&D"),
        ("Court A<br/> Court B", "Court A, Court B"),
        ("Ben &amp;amp; Jerry", "Ben & Jerry"),
    ],
)
def test_clean_inline(value: str | None, expected: str | None) -> None:
    assert clean_inline(value) == expected


@given(st.text())
def test_html_to_text_never_raises(value: str) -> None:
    html_to_text(value)
