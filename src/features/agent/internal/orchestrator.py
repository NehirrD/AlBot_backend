import logging
from dataclasses import asdict

from features.agent.steps.base import BaseStep
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import DEFAULT_NEXT, Step, check
from features.agent.internal.gateways import StepContext
from features.agent.internal.llm_client import LLMCallFailed, LLMCallMetrics
from features.agent.internal.progress import DEFAULT_FAILED_REASON, RUN_COMPLETED, RUN_FAILED
from features.agent.internal.run_output import RunOutput
from features.agent.models import RunStatus
from features.agent.internal.run_state import RunState
from collections.abc import Awaitable, Callable
from features.agent.internal.policy import RunPolicy

logger = logging.getLogger(__name__)


class Orchestrator:
    def __init__(
        self,
        steps: list[BaseStep],
        ctx: StepContext,
        repository=None,
        output: RunOutput | None = None,
        policy: RunPolicy | None = None,
    ):
        self.steps = {s.name: s for s in steps}
        self.ctx = ctx
        self.repository = repository
        # The single exit: egress check before saving, Redis publish after saving.
        self.output = output
        self.policy = policy or RunPolicy()

    async def _save(
        self,
        dossier: ContextDossier,
        step: Step | None = None,
        status: RunStatus | None = None,
        error: str | None = None,
        finished: bool = False,
    ) -> None:
        if self.repository is None:
            return
        new_events = dossier.events[dossier.saved :]
        if self.output is not None:
            await self.output.check_events(new_events)
        await self.repository.save_checkpoint(
            dossier,
            current_step=step.value if step else None,
            status=status,
            last_error=error,
            finished=finished,
        )
        if self.output is not None:
            await self.output.publish(dossier.run_id, new_events)

    def _make_progress(self, dossier: ContextDossier, current: Step):
        async def progress(message: str) -> None:
            dossier.add("step_progress", "orchestrator", current, public_message=message)
            await self._save(dossier, step=current)

        return progress

    @staticmethod
    def _record_llm_calls(dossier: ContextDossier, step: Step, calls: list[LLMCallMetrics]) -> None:
        """Writes one llm_call journal row per LLM request and adds its cost to the snapshot.

        The rows are saved by the next checkpoint, in the same transaction as the
        step's other rows and the snapshot. A missing cost counts as 0.
        """
        for call in calls:
            dossier.state.cost_usd += call.cost_usd or 0.0
            dossier.add(
                "llm_call",
                f"llm_{call.alias.removeprefix('albot-')}",
                step,
                summary="LLM request completed" if call.model else "LLM request failed",
                data=asdict(call),
            )

    def _apply_policy(self, dossier: ContextDossier, current: Step, nxt: Step) -> Step:
        """Applies the limits when the run loops back (VALIDATE -> PLAN).
        If a limit is reached, goes to RANK instead and writes limit_reached to the journal.
        Otherwise advances the counters.
        """
        if not (current == Step.VALIDATE and nxt == Step.PLAN):
            return nxt
        state = dossier.state
        reason = self.policy.replan_blocked(state)
        if reason:
            dossier.add("limit_reached", "orchestrator", current, summary=reason)
            return Step.RANK
        state.replan_count += 1
        state.round += 1
        return nxt

    async def _finish(self, dossier: ContextDossier, final: Step, error: str | None = None) -> Step:
        """Writes the terminal event and finishes the run.
        A failure is kept in status; current_step is not overwritten.
        """
        done = final == Step.DONE
        if done:
            dossier.state.current_step = Step.DONE
            dossier.add(RUN_COMPLETED, "orchestrator", final)
        else:
            # state.current_step is left alone: resume continues from the step that failed
            dossier.add(
                RUN_FAILED,
                "orchestrator",
                final,
                summary=error or "",
                public_message=DEFAULT_FAILED_REASON,
            )
        await self._save(
            dossier,
            step=Step.DONE if done else None,  # on failure current_step is not written
            status=RunStatus.COMPLETED if done else RunStatus.FAILED,
            error=error,
            finished=True,
        )
        return final

    async def run(
        self,
        context_dossier: ContextDossier,
        start: Step | None = None,
        after_step: Callable[[], Awaitable[bool]] | None = None,
    ) -> Step | None:
        """Runs the steps until DONE or FAILED and returns the final step.

        ``after_step`` is awaited after every saved step (the worker renews its lease
        there). If it returns False, another worker owns the run now: the loop stops
        without marking the run failed and without writing more checkpoints, and
        None is returned.
        """
        if not context_dossier.events:
            context_dossier.add("user_message", "user", summary=context_dossier.user_query)
        await self._save(context_dossier, status=RunStatus.RUNNING)
        current = start or context_dossier.state.current_step
        while current not in (Step.DONE, Step.FAILED):
            step = self.steps.get(current)
            if step is None:
                context_dossier.add(
                    "decision",
                    "orchestrator",
                    current,
                    summary=f"{current.value} not implemented, stopping",
                )
                return await self._finish(
                    context_dossier, Step.FAILED, error=f"Step {current.value} is not implemented"
                )
            context_dossier.state.current_step = current
            context_dossier.add("step_started", "orchestrator", current)
            await self._save(context_dossier, step=current)
            try:
                result = await step.run(
                    context_dossier, self.ctx, self._make_progress(context_dossier, current)
                )
                self._record_llm_calls(context_dossier, current, result.llm_calls)
                context_dossier.add(
                    "step_finished",
                    "orchestrator",
                    current,
                    result.summary,
                    result.public_message,
                    result.data,
                )
                nxt = result.next or DEFAULT_NEXT[current]
                nxt = self._apply_policy(context_dossier, current, nxt)
                check(current, nxt)
                context_dossier.state.current_step = nxt
                # step_finished + snapshot + current_step=nxt in one commit
                await self._save(context_dossier, step=nxt)
            except Exception as e:
                if isinstance(e, LLMCallFailed):
                    self._record_llm_calls(context_dossier, current, e.calls)
                context_dossier.add("error", "orchestrator", current, summary=str(e))
                return await self._finish(context_dossier, Step.FAILED, error=str(e))
            # The step is finished and saved -> renew the lease.
            if after_step is not None and not await after_step():
                logger.warning(
                    "run=%s lease lost after step=%s, another worker owns it now; stopping",
                    context_dossier.run_id,
                    current.value,
                )
                return None
            current = nxt

        if current == Step.DONE and self.repository is not None:
            try:
                recs = await self._final_recommendations(context_dossier.state)
                if self.output is not None:
                    recs = await self.output.check_recommendations(recs)
                await self.repository.save_recommendations(context_dossier.run_id, recs)
            except Exception as e:
                context_dossier.add(
                    "error",
                    "orchestrator",
                    Step.RANK,
                    summary=f"saving recommendations failed: {e}",
                )
                return await self._finish(context_dossier, Step.FAILED, error=str(e))

        return await self._finish(context_dossier, current)

    async def _final_recommendations(self, state: RunState) -> list[dict]:
        """Turns the snapshot ids into products (save_recommendations needs full products)."""
        products = {
            str(p["id"]): p
            for p in await self.ctx.dataset.get_many(
                [r["product_id"] for r in state.recommendations]
            )
        }
        return [
            {
                "rank": r["rank"],
                "product": products[r["product_id"]],
                "score": r["score"],
                "reason": r["reason"],
            }
            for r in state.recommendations
            if r["product_id"] in products
        ]
