"""Egress guard: masks a few banned words.

PLACEHOLDER. The word list is tiny and hard-coded so the egress pipeline has a
second guard to show ordering. Replace it with a real list (or a real
moderation check) before relying on it.
"""

import re

from features.agent.pipelines.base import Guard, GuardPayload, GuardResult

# Placeholder list. Lower case; matched as whole words, case-insensitive.
BANNED_WORDS = ["salak", "aptal", "idiot"]

WORD_MASK = "***"

_PATTERN = re.compile(r"\b(" + "|".join(re.escape(w) for w in BANNED_WORDS) + r")\b", re.IGNORECASE)


class BannedWordsGuard(Guard):
    name = "banned_words"

    async def check(self, payload: GuardPayload) -> GuardResult:
        text = _PATTERN.sub(WORD_MASK, payload.text)
        if text == payload.text:
            return GuardResult.ok()
        return GuardResult.ok(GuardPayload(text=text, metadata=payload.metadata))
