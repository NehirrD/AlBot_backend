from features.agent.internal.fsm import Step
from features.agent.steps.base import BaseStep, StepResult


class ValidateStep(BaseStep):
    name = Step.VALIDATE

    async def run(self, context_dossier, ctx):
        state = context_dossier.state
        filters = state.filters
        products = await ctx.dataset.get_many(state.product_ids)
        req = filters["requirements"]
        max_price = filters["max_price"]
        min_ram = req.get("min_ram_gb") or 0

        valid = []
        for p in products:
            if max_price is not None and p["price"] > max_price:
                continue
            if (p.get("ram_gb") or 0) < min_ram:
                continue
            if req.get("gpu") == "dedicated" and p.get("gpu") in (None, "integrated"):
                continue
            valid.append(p)

        state.valid_ids = [str(p["id"]) for p in valid]

        if valid:
            message = f"{len(valid)} laptop kriterlerine uyuyor, en uygun olanları sıralıyorum..."
        else:
            message = "Kriterlerine uyan laptop bulamadım."
        return StepResult(
            data={"passed": len(valid), "total": len(products)},
            summary=f"{len(valid)} of {len(products)} products passed",
            public_message=message,
        )