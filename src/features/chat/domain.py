# Pure business rules of chat sessions and messages, with no framework dependencies.
import json

TITLE_MAX_CHARS = 80


def title_from(text: str) -> str:
    """The title of a chat: its first message on one line, cut to TITLE_MAX_CHARS."""
    title = " ".join(text.split())
    if len(title) <= TITLE_MAX_CHARS:
        return title
    return title[: TITLE_MAX_CHARS - 1].rstrip() + "…"


# Max size of the history that we send to the LLM (characters)
HISTORY_MAX_CHARS = 4000


def trim_history(messages: list[dict], max_chars: int = HISTORY_MAX_CHARS) -> list[dict]:
    """Takes messages (oldest first) and returns the newest ones that fit."""
    kept: list[dict] = []
    used = 0
    # Start from the newest message and go back.
    for message in reversed(messages):
        size = len(json.dumps(message, ensure_ascii=False))
        if used + size > max_chars:
            break  # no more space: all older messages are dropped
        kept.append(message)
        used += size
    kept.reverse()  # the LLM reads from oldest to newest
    return kept
