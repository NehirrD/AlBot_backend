"""Egress guard: masks e-mail addresses and Turkish phone numbers.

PLACEHOLDER. This is a simple regex example, not a complete PII filter.
"""

import re

from features.agent.pipelines.base import Guard, GuardPayload, GuardResult

EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# Turkish numbers: optional +90 / 90 / 0 prefix, then 10 digits starting with 2-5
# (5xx = mobile, 2xx-4xx = landline). Spaces, dashes and brackets are allowed.
# Examples: "0532 123 45 67", "+90 (212) 555-12-34", "5321234567".
PHONE_PATTERN = re.compile(
    r"(?<!\d)(?:\+?90[\s-]?|0)?\(?[2-5]\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)"
)

EMAIL_MASK = "[email hidden]"
PHONE_MASK = "[phone hidden]"


class PiiMaskingGuard(Guard):
    name = "pii_masking"

    async def check(self, payload: GuardPayload) -> GuardResult:
        text = EMAIL_PATTERN.sub(EMAIL_MASK, payload.text)
        text = PHONE_PATTERN.sub(PHONE_MASK, text)
        if text == payload.text:
            return GuardResult.ok()
        return GuardResult.ok(GuardPayload(text=text, metadata=payload.metadata))
