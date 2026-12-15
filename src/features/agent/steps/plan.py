from features.agent.dtos import SearchFilters
from features.agent.internal.fsm import Step
from features.agent.steps.base import BaseStep, StepResult


class PlanStep(BaseStep):
    name = Step.PLAN

    async def run(self, context_dossier, ctx):
        raw = await ctx.llm.plan(context_dossier.user_query)
        # SearchFilters(**raw) LLM cevabını doğrular. Fazla alanları yok sayar, tip hatası varsa hata verir
        filters = SearchFilters(**raw)
        context_dossier.state.filters = filters.model_dump(mode="json")

        message = "İsteğini analiz ettim"
        if filters.explanation:
            message += f": {filters.explanation}"
        message += " Uygun laptopları arıyorum..."

        return StepResult(
            data={"filters": context_dossier.state.filters},
            summary=f"use_case={filters.use_case}, requirements={filters.requirements}, max_price={filters.max_price}",
            public_message=message,
        )