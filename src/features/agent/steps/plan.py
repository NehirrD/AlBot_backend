from features.agent.dtos import SearchFilters
from features.agent.internal.fsm import Step
from features.agent.steps.base import BaseStep, StepResult


class PlanStep(BaseStep):
    name = Step.PLAN

    async def run(self, context_dossier, ctx, progress):
        state = context_dossier.state
        # round > 1 ve önceki filtreler varsa bu bir yeniden planlama turudur
        replanning = state.round > 1 and state.filters is not None
        await progress("Kriterlerini yeniden değerlendiriyorum..." if replanning
                       else "İsteğini analiz ediyorum, bu birkaç saniye sürebilir...")
        if replanning:
            raw = await ctx.llm.replan(
                context_dossier.user_query, state.filters,
                len(state.valid_ids), len(state.product_ids),
            )
        else:
            raw = await ctx.llm.plan(context_dossier.user_query)
        filters = SearchFilters(**raw)
        state.filters = filters.model_dump(mode="json")

        if replanning:
            message = "Yeterince uygun laptop çıkmadı, kriterleri yeniden değerlendirdim"
        else:
            message = "İsteğini analiz ettim"
        if filters.explanation:
            message += f": {filters.explanation}"
        message += " Uygun laptopları arıyorum..."

        return StepResult(
            data={"filters": state.filters, "replan": replanning},
            summary=f"use_case={filters.use_case}, requirements={filters.requirements}, max_price={filters.max_price}",
            public_message=message,
        )