from dataclasses import asdict

from features.agent.steps.base import BaseStep
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import DEFAULT_NEXT, Step, check
from features.agent.internal.gateways import ContextToolBox
from features.agent.internal.progress import DEFAULT_FAILED_REASON, RUN_COMPLETED, RUN_FAILED
from features.agent.internal.run_output import RunOutput
from features.agent.models import JobStatus


class Orchestrator:
    def __init__(self, steps: list[BaseStep], context_tool_box: ContextToolBox,
                 repository=None, output: RunOutput | None = None):
        self.steps = {s.name: s for s in steps}
        self.context_tool_box = context_tool_box
        self.repository = repository
        # The single exit: egress check before saving, Redis publish after saving.
        self.output = output

    async def _save(self, dossier: ContextDossier, step: Step | None = None,
                    status: JobStatus | None = None, error: str | None = None,
                    finished: bool = False) -> None:
        if self.repository is None:
            return
        new_events = dossier.events[dossier.saved:]
        if self.output is not None:
            await self.output.check_events(new_events)  # 1. egress, before anything is stored
        await self.repository.flush_events(dossier)  # 2. journal (source of truth)
        await self.repository.update_job(
            dossier.job_id,
            current_step=step.value if step else None,
            status=status, last_error=error, finished=finished,
        )
        if self.output is not None:
            # 3. live fan-out, after the run row is updated: a client that gets
            # "result" and fetches the result at once already sees "completed".
            await self.output.publish(dossier.job_id, new_events)

    async def _finish(self, dossier: ContextDossier, final: Step, error: str | None = None) -> Step:
        """Writes the terminal journal event (it closes the SSE stream) and marks the run finished."""
        done = final == Step.DONE
        if done:
            dossier.add(RUN_COMPLETED, "orchestrator", final)
        else:
            dossier.add(RUN_FAILED, "orchestrator", final, summary=error or "",
                        public_message=DEFAULT_FAILED_REASON)
        await self._save(dossier, step=final,
                         status=JobStatus.COMPLETED if done else JobStatus.FAILED,
                         error=error, finished=True)
        return final

    @staticmethod
    def _record_llm_calls(dossier: ContextDossier, step: Step, calls) -> None:
        for call in calls:
            actor = f"llm_{call.model.removeprefix('albot-')}"
            dossier.add(
                "llm_call",
                actor,
                step,
                summary="LLM request completed",
                data=asdict(call),
            )

    async def run(self, context_dossier: ContextDossier, start: Step | None = None) -> Step:
        if not context_dossier.events:
            context_dossier.add("user_message", "user", summary=context_dossier.user_query)
        await self._save(context_dossier, status=JobStatus.RUNNING)
        current = start or context_dossier.resume_step()
        while current not in (Step.DONE, Step.FAILED):
            step = self.steps.get(current)
            if step is None:
                context_dossier.add("decision", "orchestrator", current,
                                    summary=f"{current.value} not implemented, stopping")
                current = Step.FAILED
                break
            context_dossier.add("step_started", "orchestrator", current)
            await self._save(context_dossier, step=current)
            try:
                result = await step.run(context_dossier, self.context_tool_box)
                self._record_llm_calls(context_dossier, current, result.llm_calls)
                context_dossier.add("step_finished", "orchestrator", current,
                                    result.summary, result.public_message, result.data)
                nxt = result.next or DEFAULT_NEXT[current]
                check(current, nxt)  # FSM kontrolü
                await self._save(context_dossier)
            except Exception as e:
                self._record_llm_calls(context_dossier, current, getattr(e, "calls", []))
                context_dossier.add("error", "orchestrator", current, summary=str(e))
                return await self._finish(context_dossier, Step.FAILED, error=str(e))
            current = nxt

        if current == Step.DONE and self.repository is not None:
            try:
                recs = (context_dossier.get(Step.RANK) or {}).get("recommendations", [])
                if self.output is not None:
                    recs = await self.output.check_recommendations(recs)  # egress on the final result
                await self.repository.save_recommendations(context_dossier.job_id, recs)
            except Exception as e:
                context_dossier.add("error", "orchestrator", Step.RANK,
                                    summary=f"saving recommendations failed: {e}")
                return await self._finish(context_dossier, Step.FAILED, error=str(e))

        return await self._finish(context_dossier, current)
