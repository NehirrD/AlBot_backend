import json

from pydantic import BaseModel, Field

from features.agent.internal.fsm import Step
from features.agent.internal.llm_client import LLMCallMetrics
from features.agent.internal.prompts import RANK_SYSTEM_PROMPT
from features.agent.steps.base import BaseStep, StepResult

TOP_N = 3  # kullanıcıya en fazla kaç öneri gösterilecek


class RankedRecommendation(BaseModel):
    id: str
    score: float | None = None
    reason: str = ""


class RankResponse(BaseModel):
    recommendations: list[RankedRecommendation] = Field(default_factory=list)


class RankStep(BaseStep):
    name = Step.RANK

    async def run(self, context_dossier, context_tool_box):
        products = context_dossier.get(Step.VALIDATE)["products"]

        # Elde ürün yoksa LLM'e sormanın anlamı yok
        if not products:
            return StepResult(
                data={"recommendations": []},
                summary="no products to rank",
                public_message="Kriterlerine uyan laptop bulamadım. İsteğini biraz değiştirip tekrar deneyebilirsin.",
            )

        filters = context_dossier.get(Step.PLAN)["filters"]
        note = "ranked by LLM"
        llm_calls: list[LLMCallMetrics] = []
        try:
            payload = {
                "user_request": context_dossier.user_query,
                "requirements": filters.get("requirements", {}),
                "candidates": products,
            }
            result = await context_tool_box.llm.ask_json(
                model="albot-strong",
                system=RANK_SYSTEM_PROMPT,
                user=json.dumps(payload, ensure_ascii=False),
                schema=RankResponse,
            )
            llm_calls = result.calls
            raw = result.value.model_dump(mode="json")
            recs = self._from_llm(raw, products)
            if not recs:
                note = "LLM returned no usable ranking, fallback used"
        except Exception as error:  # LLM hatası job'ı düşürmesin
            recs = []
            note = f"LLM ranking failed ({error}), fallback used"
            llm_calls = getattr(error, "calls", [])

        if not recs:
            recs = self._fallback(products)

        return StepResult(
            data={"recommendations": recs},
            summary=f"{len(recs)} recommendations, {note}",
            public_message=f"İşte sana en uygun {len(recs)} laptop:",
            llm_calls=llm_calls,
        )

    @staticmethod
    def _from_llm(raw: dict, products: list[dict]) -> list[dict]:
        by_id = {str(p["id"]): p for p in products}  # çapraz kontrol: sadece bizim ürünlerimiz
        recs, seen = [], set()
        for item in raw.get("recommendations", []):
            pid = str(item.get("id"))
            if pid not in by_id or pid in seen:  # uydurma ya da tekrar eden id'yi atla
                continue
            seen.add(pid)
            recs.append({
                "rank": len(recs) + 1,
                "product": by_id[pid],  # ürün bilgisi bizim verimizden, LLM'den değil
                "score": RankStep._score(item.get("score")),
                "reason": str(item.get("reason", "")).strip(),
            })
            if len(recs) == TOP_N:
                break
        return recs

    @staticmethod
    def _score(value) -> float | None:
        try:
            return max(0.0, min(100.0, float(value)))  # 0-100 arasına sıkıştır
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _fallback(products: list[dict]) -> list[dict]:
        # LLM çalışmazsa: önce çok RAM, sonra ucuz fiyat
        best = sorted(products, key=lambda p: (-(p.get("ram_gb") or 0), p["price"]))[:TOP_N]
        return [
            {"rank": i, "product": p, "score": None,
             "reason": f"{p.get('ram_gb')} GB RAM, {p.get('gpu')}, {p['price']} TL"}
            for i, p in enumerate(best, start=1)
        ]
