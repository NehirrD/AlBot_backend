from features.agent.dtos import SearchFilters
from features.agent.internal.fsm import Step
from features.agent.internal.prompts import PLAN_SYSTEM_PROMPT
from features.agent.steps.base import BaseStep, StepResult


class PlanStep(BaseStep):
    name = Step.PLAN

    async def run(self, context_dossier, context_tool_box):
        result = await context_tool_box.llm.ask_json(
            model="albot-cheap",
            system=PLAN_SYSTEM_PROMPT,
            user=context_dossier.user_query,
            schema=SearchFilters,
        )
        filters = result.value

        message = "İsteğini analiz ettim"
        if filters.explanation:
            message += f": {filters.explanation}"
        message += " Uygun laptopları arıyorum..."

        return StepResult(
            data={"filters": filters.model_dump(mode="json")},
            summary=f"use_case={filters.use_case}, requirements={filters.requirements}, max_price={filters.max_price}",
            public_message=message,
            llm_calls=result.calls,
        )
