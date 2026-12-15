from features.agent.internal.fsm import Step
from features.agent.steps.base import BaseStep, StepResult


class CollectStep(BaseStep):
    name = Step.COLLECT

    async def run(self, context_dossier, ctx):
        products = await ctx.dataset.all()
        return StepResult(
            data={"products": products},
            summary=f"{len(products)} products collected",
            public_message=f"{len(products)} laptop buldum, kriterlerine uyup uymadığını kontrol ediyorum...",
        )