from features.agent.internal.fsm import Step
from features.agent.steps.base import BaseStep, StepResult


class CollectStep(BaseStep):
    name = Step.COLLECT

    async def run(self, context_dossier, ctx, progress):
        products = await ctx.dataset.all()
        state = context_dossier.state
        state.product_ids = [str(p["id"]) for p in products]
        state.valid_ids = []
        return StepResult(
            data={"count": len(products)},
            summary=f"{len(products)} products collected",
            public_message=(
                f"{len(products)} laptop buldum, kriterlerine uyup uymadığını kontrol ediyorum..."
            ),
        )
