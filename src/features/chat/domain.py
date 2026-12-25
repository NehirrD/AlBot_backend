# Pure business rules of chat sessions and messages, with no framework dependencies.

TITLE_MAX_CHARS = 80


def title_from(text: str) -> str:
    """The title of a chat: its first message on one line, cut to TITLE_MAX_CHARS."""
    title = " ".join(text.split())
    if len(title) <= TITLE_MAX_CHARS:
        return title
    return title[: TITLE_MAX_CHARS - 1].rstrip() + "…"
