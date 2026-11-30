from __future__ import annotations

from oo.tui import links


def test_an_address_in_what_someone_wrote_opens_on_a_click():
    found = links.linked("See https://example.com/a?b=1, and (https://example.com/c).")
    assert found.plain == "See https://example.com/a?b=1, and (https://example.com/c)."
    opened = [(found.plain[s.start : s.end], s.style) for s in found.spans]
    assert [text for text, _ in opened] == ["https://example.com/a?b=1", "https://example.com/c"]
    first = opened[0][1]
    assert not isinstance(first, str) and first.link == "https://example.com/a?b=1"
    assert first.meta == {"@click": "app.visit('https://example.com/a?b=1')"}


def test_text_without_an_address_is_left_as_it_is():
    assert links.linked("Nothing to open here.").spans == []
