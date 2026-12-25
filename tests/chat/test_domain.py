import pytest

from features.chat.domain import TITLE_MAX_CHARS, title_from


@pytest.mark.parametrize(
    "text,title",
    [
        ("  16 GB\n\n RAM\tlaptop ", "16 GB RAM laptop"),
        ("x" * TITLE_MAX_CHARS, "x" * TITLE_MAX_CHARS),
        ("x" * (TITLE_MAX_CHARS + 1), "x" * (TITLE_MAX_CHARS - 1) + "…"),
    ],
)
def test_title_is_the_message_on_one_short_line(text, title):
    assert title_from(text) == title
