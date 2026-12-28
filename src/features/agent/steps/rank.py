import json

from pydantic import BaseModel, Field

from features.agent.internal.fsm import Step
from features.agent.internal.llm_client import LLMCallFailed, LLMCallMetrics
from features.agent.internal.prompts import RANK_SYSTEM_PROMPT
from features.agent.steps.base import BaseStep, StepResult

TOP_N = 3  # max number of recommendations shown to the user
RANK_MODEL = "albot-strong"
RANK_TEMPERATURE = 0.3


class RankedRecommendation(BaseModel):
    id: str
    score: float | None = None
    reason: str = ""


class RankResponse(BaseModel):
    recommendations: list[RankedRecommendation] = Field(default_factory=list)


class RankStep(BaseStep):
    name = Step.RANK

    async def run(self, context_dossier, ctx, progress):
        state = context_dossier.state
        products = await ctx.dataset.get_many(state.valid_ids)

        if not products:
            state.recommendations = []
            return StepResult(
                data={"count": 0},
                summary="no products to rank",
                public_message=(
                    "Kriterlerine uyan laptop bulamadım. "
                    "İsteğini biraz değiştirip tekrar deneyebilirsin."
                ),
            )

        note = "ranked by LLM"
        await progress("Uygun laptopları senin için sıralıyorum...")
        llm_calls: list[LLMCallMetrics] = []
        try:
            payload = {
                "user_request": context_dossier.user_query,
                "requirements": (state.filters or {}).get("requirements", {}),
                "candidates": products,
            }
            # Send old messages so the LLM knows what "cheaper" means.
            if context_dossier.history:
                payload["history"] = context_dossier.history
            result = await ctx.llm.ask_json(
                model=RANK_MODEL,
                system=RANK_SYSTEM_PROMPT,
                user=json.dumps(payload, ensure_ascii=False),
                schema=RankResponse,
                temperature=RANK_TEMPERATURE,
            )
            llm_calls = result.calls
            raw = result.value.model_dump(mode="json")
            recs = self._from_llm(raw, products)
            if not recs:
                note = "LLM returned no usable ranking, fallback used"
        except Exception as error:
            recs = []
            note = f"LLM ranking failed ({error}), fallback used"
            if isinstance(error, LLMCallFailed):
                llm_calls = error.calls

        if not recs:
            recs = self._fallback(products)

        state.recommendations = [
            {
                "rank": r["rank"],
                "product_id": str(r["product"]["id"]),
                "score": r["score"],
                "reason": r["reason"],
            }
            for r in recs
        ]
        return StepResult(
            data={"count": len(recs)},
            summary=f"{len(recs)} recommendations, {note}",
            public_message=f"İşte sana en uygun {len(recs)} laptop:",
            llm_calls=llm_calls,
        )

    @staticmethod
    def _from_llm(raw: dict, products: list[dict]) -> list[dict]:
        by_id = {str(p["id"]): p for p in products}  # cross-check: only our own products
        recs, seen = [], set()
        for item in raw.get("recommendations", []):
            pid = str(item.get("id"))
            if pid not in by_id or pid in seen:  # skip invented or repeated ids
                continue
            seen.add(pid)
            recs.append(
                {
                    "rank": len(recs) + 1,
                    "product": by_id[pid],  # product data comes from our data, not from the LLM
                    "score": RankStep._score(item.get("score")),
                    "reason": str(item.get("reason", "")).strip(),
                }
            )
            if len(recs) == TOP_N:
                break
        return recs

    @staticmethod
    def _score(value) -> float | None:
        try:
            return max(0.0, min(100.0, float(value)))  # clamp to 0-100
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _fallback(products: list[dict]) -> list[dict]:
        # if the LLM fails: most RAM first, then lowest price
        best = sorted(products, key=lambda p: (-(p.get("ram_gb") or 0), p["price"]))[:TOP_N]
        return [
            {
                "rank": i,
                "product": p,
                "score": None,
                "reason": f"{p.get('ram_gb')} GB RAM, {p.get('gpu')}, {p['price']} TL",
            }
            for i, p in enumerate(best, start=1)
        ]
