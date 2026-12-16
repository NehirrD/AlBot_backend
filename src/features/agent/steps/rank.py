from features.agent.internal.fsm import Step
from features.agent.steps.base import BaseStep, StepResult

TOP_N = 3  # kullanıcıya en fazla kaç öneri gösterilecek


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
                public_message="Kriterlerine uyan laptop bulamadım. İsteğini biraz değiştirip tekrar deneyebilirsin.",
            )

        note = "ranked by LLM"
        await progress("Uygun laptopları senin için sıralıyorum...")
        try:
            raw = await ctx.llm.rank(context_dossier.user_query, state.filters, products)
            recs = self._from_llm(raw, products)
            if not recs:
                note = "LLM returned no usable ranking, fallback used"
        except Exception as error:
            recs = []
            note = f"LLM ranking failed ({error}), fallback used"

        if not recs:
            recs = self._fallback(products)

        state.recommendations = [
            {"rank": r["rank"], "product_id": str(r["product"]["id"]),
             "score": r["score"], "reason": r["reason"]}
            for r in recs
        ]
        return StepResult(
            data={"count": len(recs)},
            summary=f"{len(recs)} recommendations, {note}",
            public_message=f"İşte sana en uygun {len(recs)} laptop:",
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