import asyncio

from features.agent import registration
from features.agent.pipelines.base import Guard, GuardPayload, GuardResult, Pipeline
from features.agent.pipelines.guards.banned_words import WORD_MASK, BannedWordsGuard
from features.agent.pipelines.guards.max_length import MaxLengthGuard
from features.agent.pipelines.guards.pii_masking import EMAIL_MASK, PHONE_MASK, PiiMaskingGuard


class AppendGuard(Guard):
    """Appends a letter so the test can see the order guards ran in."""

    def __init__(self, letter: str, log: list[str]):
        self.name = f"append_{letter}"
        self.letter = letter
        self.log = log

    async def check(self, payload: GuardPayload) -> GuardResult:
        self.log.append(self.name)
        return GuardResult.ok(
            GuardPayload(text=payload.text + self.letter, metadata=payload.metadata)
        )


class BlockGuard(Guard):
    name = "block"

    def __init__(self, log: list[str]):
        self.log = log

    async def check(self, payload: GuardPayload) -> GuardResult:
        self.log.append(self.name)
        return GuardResult.block("blocked for test")


def test_guards_run_in_list_order():
    log: list[str] = []
    pipeline = Pipeline([AppendGuard("a", log), AppendGuard("b", log), AppendGuard("c", log)])

    result = asyncio.run(pipeline.run(GuardPayload(text="x")))

    assert result.passed
    assert result.payload.text == "xabc"
    assert log == ["append_a", "append_b", "append_c"]


def test_pipeline_stops_at_first_block():
    log: list[str] = []
    pipeline = Pipeline([AppendGuard("a", log), BlockGuard(log), AppendGuard("b", log)])

    result = asyncio.run(pipeline.run(GuardPayload(text="x")))

    assert not result.passed
    assert result.reason == "blocked for test"
    assert result.blocked_by == "block"
    assert log == ["append_a", "block"]  # append_b never ran


def test_max_length_guard():
    guard = MaxLengthGuard(max_chars=5)
    assert asyncio.run(guard.check(GuardPayload(text="12345"))).passed
    result = asyncio.run(guard.check(GuardPayload(text="123456")))
    assert not result.passed and "too long" in result.reason


def test_pii_guard_masks_email_and_phone():
    text = "Bana ali.veli@example.com ya da 0532 123 45 67 adresinden ulaş. Fiyat 38000 TL."

    result = asyncio.run(PiiMaskingGuard().check(GuardPayload(text=text, metadata={"k": 1})))

    assert result.passed
    masked = result.payload.text
    assert "ali.veli@example.com" not in masked and EMAIL_MASK in masked
    assert "0532 123 45 67" not in masked and PHONE_MASK in masked
    assert "38000 TL" in masked  # prices are not phone numbers
    assert result.payload.metadata == {"k": 1}


def test_pii_guard_masks_other_phone_formats():
    guard = PiiMaskingGuard()
    for phone in ["+90 (212) 555-12-34", "5321234567", "+905321234567"]:
        masked = asyncio.run(guard.check(GuardPayload(text=f"tel: {phone}"))).payload.text
        assert masked == f"tel: {PHONE_MASK}", phone


def test_pii_guard_leaves_clean_text_unchanged():
    result = asyncio.run(PiiMaskingGuard().check(GuardPayload(text="16 GB RAM, RTX 4050")))
    assert result.passed and result.payload is None


def test_banned_words_guard_masks_whole_words_only():
    guard = BannedWordsGuard()

    masked = asyncio.run(guard.check(GuardPayload(text="Bu SALAK bir fikir"))).payload.text
    assert masked == f"Bu {WORD_MASK} bir fikir"
    assert (
        asyncio.run(guard.check(GuardPayload(text="salakca"))).payload is None
    )  # not a whole word


def test_egress_pipeline_runs_registered_guards_in_order():
    pipeline = registration.build_egress_pipeline()
    assert [g.name for g in pipeline.guards] == ["pii_masking", "banned_words"]

    text = "aptal soru, bana ali@example.com adresinden yaz"
    result = asyncio.run(pipeline.run(GuardPayload(text=text)))

    assert result.passed
    assert result.payload.text == f"{WORD_MASK} soru, bana {EMAIL_MASK} adresinden yaz"
