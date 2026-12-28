import json

from features.agent.dtos import SearchFilters
from features.agent.internal.fsm import Step
from features.agent.internal.prompts import PLAN_SYSTEM_PROMPT, REPLAN_SYSTEM_PROMPT
from features.agent.steps.base import BaseStep, StepResult

PLAN_MODEL = "albot-cheap"
PLAN_TEMPERATURE = 0.2  # used for the first plan and for re-plans


class PlanStep(BaseStep):
    name = Step.PLAN

    async def run(self, context_dossier, ctx, progress):
        state = context_dossier.state
        # round > 1 and earlier filters exist -> this is a re-plan round
        replanning = state.round > 1 and state.filters is not None
        await progress(
            "Kriterlerini yeniden değerlendiriyorum..."
            if replanning
            else "İsteğini analiz ediyorum, bu birkaç saniye sürebilir..."
        )
        history = context_dossier.history
        if replanning:
            payload = {
                "user_request": context_dossier.user_query,
                "previous_filters": state.filters,
                "result": {"passed": len(state.valid_ids), "total": len(state.product_ids)},
            }
            if history:
                payload["history"] = history
            system, user = REPLAN_SYSTEM_PROMPT, json.dumps(payload, ensure_ascii=False)
        elif history:
            # Not the first message: send the history with the new request.
            payload = {"history": history, "user_request": context_dossier.user_query}
            system, user = PLAN_SYSTEM_PROMPT, json.dumps(payload, ensure_ascii=False)
        else:
            # First message of the chat: same as before.
            system, user = PLAN_SYSTEM_PROMPT, context_dossier.user_query

        # Ask the LLM. This runs for all three cases above.
        result = await ctx.llm.ask_json(
            model=PLAN_MODEL,
            system=system,
            user=user,
            schema=SearchFilters,
            temperature=PLAN_TEMPERATURE,
        )
        filters = result.value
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
            summary=(
                f"use_case={filters.use_case}, requirements={filters.requirements}, "
                f"max_price={filters.max_price}"
            ),
            public_message=message,
            llm_calls=result.calls,
        )
