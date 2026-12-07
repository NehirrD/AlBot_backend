from features.agent.internal.fsm import Step
from features.agent.steps.base import BaseStep, StepResult


class ValidateStep(BaseStep):
    name = Step.VALIDATE

    async def run(self, context_dossier, context_tool_box):
        filters = context_dossier.get(Step.PLAN)["filters"]
        products = context_dossier.get(Step.COLLECT)["products"]
        req = filters["requirements"]
        max_price = filters["max_price"]
        min_ram = req.get("min_ram_gb") or 0  # LLM null döndürürse 0 say

        valid = []
        for p in products:
            if max_price is not None and p["price"] > max_price:
                continue
            if (p.get("ram_gb") or 0) < min_ram:  # RAM bilgisi yoksa ürünü ele
                continue
            if req.get("gpu") == "dedicated" and p.get("gpu") in (None, "integrated"):
                continue
            valid.append(p)

        if valid:
            message = f"{len(valid)} laptop kriterlerine uyuyor, en uygun olanları sıralıyorum..."
        else:
            message = "Kriterlerine uyan laptop bulamadım."
        return StepResult(
            data={"products": valid},
            summary=f"{len(valid)} of {len(products)} products passed",
            public_message=message,
        )