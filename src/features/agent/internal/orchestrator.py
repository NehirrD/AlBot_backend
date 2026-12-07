from features.agent.steps.base import BaseStep
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import DEFAULT_NEXT, Step, check
from features.agent.internal.gateways import ContextToolBox
from features.agent.models import JobStatus


class Orchestrator:
    def __init__(self, steps: list[BaseStep], context_tool_box: ContextToolBox,
                 repository=None):
        self.steps = {s.name: s for s in steps}
        self.context_tool_box = context_tool_box
        self.repository = repository

    async def _save(self, dossier: ContextDossier, step: Step | None = None,
                    status: JobStatus | None = None, error: str | None = None,
                    finished: bool = False) -> None:
        if self.repository is None:
            return
        await self.repository.flush_events(dossier)
        await self.repository.update_job(
            dossier.job_id,
            current_step=step.value if step else None,
            status=status, last_error=error, finished=finished,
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
                context_dossier.add("step_finished", "orchestrator", current,
                                    result.summary, result.public_message, result.data)
                nxt = result.next or DEFAULT_NEXT[current]
                check(current, nxt)  # FSM kontrolü
                await self._save(context_dossier)
            except Exception as e:
                context_dossier.add("error", "orchestrator", current, summary=str(e))
                await self._save(context_dossier, step=Step.FAILED,
                                 status=JobStatus.FAILED, error=str(e), finished=True)
                return Step.FAILED
            current = nxt

        if current == Step.DONE and self.repository is not None:
            try:
                recs = (context_dossier.get(Step.RANK) or {}).get("recommendations", [])
                await self.repository.save_recommendations(context_dossier.job_id, recs)
            except Exception as e:
                context_dossier.add("error", "orchestrator", Step.RANK,
                                    summary=f"saving recommendations failed: {e}")
                await self._save(context_dossier, step=Step.FAILED,
                                 status=JobStatus.FAILED, error=str(e), finished=True)
                return Step.FAILED

        done = current == Step.DONE
        await self._save(context_dossier, step=current,
                         status=JobStatus.COMPLETED if done else JobStatus.FAILED,
                         finished=True)
        return current