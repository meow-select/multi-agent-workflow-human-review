"""Workflow engine: run agent steps in dependency order, pause at human
review gates, and resume exactly where it stopped.

The engine is synchronous and resumable: ``advance()`` runs every step it
can until it either finishes or blocks on a human decision. State lives in
the store, so a process restart (or a reviewer answering hours later)
continues the same run. Human decisions:

- approve          -> step succeeds, dependents unblock
- request_changes  -> agent re-runs with the feedback (capped revisions)
- reject           -> step rejected, dependents skipped, run fails
"""
from __future__ import annotations

import uuid

from .agents import Agent, default_agents
from .models import (TERMINAL_STEP, Decision, RunState, RunStatus, StepStatus,
                     WorkflowDef)
from .policy import GateDecision, ReviewPolicy
from .store import Store


class WorkflowEngine:
    def __init__(self, store: Store | None = None,
                 agents: dict[str, Agent] | None = None,
                 policy: ReviewPolicy | None = None):
        self.store = store or Store()
        self.agents = agents if agents is not None else default_agents()
        self.policy = policy or ReviewPolicy()
        self.runs: dict[str, RunState] = {}

    # -- submission -----------------------------------------------------
    def submit(self, workflow: WorkflowDef, goal: str) -> tuple[str, bool]:
        """Start a run. Returns (run_id, deduplicated)."""
        workflow.validate()
        run_id = uuid.uuid4().hex[:12]
        existing = self.store.create_run(
            run_id, workflow.content_hash(goal), workflow.name, goal)
        if existing:
            self.store.audit(existing, "run_deduplicated", {"goal": goal})
            return existing, True
        run = RunState(run_id, workflow, goal)
        self.runs[run_id] = run
        for st in run.steps.values():
            self.store.save_step(run_id, st)
        self.store.audit(run_id, "run_submitted",
                         {"workflow": workflow.name, "goal": goal,
                          "steps": [s.id for s in workflow.steps]})
        return run_id, False

    # -- execution ------------------------------------------------------
    def advance(self, run_id: str) -> RunStatus:
        run = self.runs[run_id]
        if run.status in (RunStatus.SUCCEEDED, RunStatus.FAILED,
                          RunStatus.CANCELLED):
            return run.status
        run.status = RunStatus.RUNNING
        while True:
            ready = [s for s in run.workflow.steps
                     if run.steps[s.id].status is StepStatus.PENDING
                     and all(run.steps[d].status is StepStatus.SUCCEEDED
                             for d in s.depends_on)]
            if not ready:
                break
            for step in ready:
                self._run_step(run, step.id)
        return self._settle(run)

    def _run_step(self, run: RunState, step_id: str) -> None:
        step = run.workflow.step(step_id)
        st = run.steps[step_id]
        agent = self.agents.get(step.agent)
        if agent is None:
            st.status, st.error = StepStatus.FAILED, f"no agent {step.agent!r}"
            self._persist(run, st, "step_failed", {"error": st.error})
            self._skip_dependents(run, step_id)
            return
        st.status = StepStatus.RUNNING
        context = {d: run.steps[d].output for d in step.depends_on}
        try:
            result = agent.run(step, run.goal, context, st.feedback)
        except Exception as exc:  # agent failure must not kill the engine
            st.status, st.error = StepStatus.FAILED, repr(exc)
            self._persist(run, st, "step_failed", {"error": st.error})
            self._skip_dependents(run, step_id)
            return
        st.output, st.confidence = result.output, result.confidence
        gate = self.policy.decide(step, result)
        if st.revisions > 0 and step.requires_review is not False:
            # A human asked for changes; they verify the fix themselves.
            gate = GateDecision(True, "revision re-review")
        if gate.needs_human:
            st.status = StepStatus.WAITING_REVIEW
            self._persist(run, st, "review_requested",
                          {"reason": gate.reason,
                           "confidence": result.confidence,
                           "output": result.output})
        else:
            st.status = StepStatus.SUCCEEDED
            st.reviewed_by = "policy:auto"
            self._persist(run, st, "step_auto_approved",
                          {"reason": gate.reason,
                           "confidence": result.confidence})

    def _skip_dependents(self, run: RunState, step_id: str) -> None:
        for dep in run.workflow.dependents(step_id):
            st = run.steps[dep]
            if st.status is StepStatus.PENDING:
                st.status = StepStatus.SKIPPED
                self._persist(run, st, "step_skipped",
                              {"because_of": step_id})

    def _settle(self, run: RunState) -> RunStatus:
        states = [s.status for s in run.steps.values()]
        if any(s is StepStatus.WAITING_REVIEW for s in states):
            run.status = RunStatus.WAITING_REVIEW
        elif all(s is StepStatus.SUCCEEDED for s in states):
            run.status = RunStatus.SUCCEEDED
        elif all(s in TERMINAL_STEP for s in states):
            run.status = RunStatus.FAILED
        else:
            run.status = RunStatus.RUNNING
        self.store.set_run_status(run.run_id, run.status.value)
        return run.status

    # -- human review ---------------------------------------------------
    def pending_reviews(self, run_id: str) -> list[str]:
        run = self.runs[run_id]
        return [sid for sid, st in run.steps.items()
                if st.status is StepStatus.WAITING_REVIEW]

    def review(self, run_id: str, step_id: str, decision: Decision,
               reviewer: str, feedback: str = "") -> RunStatus:
        run = self.runs[run_id]
        st = run.steps[step_id]
        if st.status is not StepStatus.WAITING_REVIEW:
            raise ValueError(f"step {step_id!r} is not waiting for review")
        step = run.workflow.step(step_id)
        self.store.audit(run_id, "review_decision",
                         {"step": step_id, "decision": decision.value,
                          "reviewer": reviewer, "feedback": feedback,
                          "output_seen": st.output})
        if decision is Decision.APPROVE:
            st.status, st.reviewed_by = StepStatus.SUCCEEDED, reviewer
            self.store.save_step(run_id, st)
        elif decision is Decision.REJECT:
            st.status, st.reviewed_by = StepStatus.REJECTED, reviewer
            st.error = feedback or "rejected by reviewer"
            self.store.save_step(run_id, st)
            self._skip_dependents(run, step_id)
        else:  # REQUEST_CHANGES
            if st.revisions >= step.max_revisions:
                st.status = StepStatus.FAILED
                st.error = f"revision limit ({step.max_revisions}) reached"
                st.reviewed_by = reviewer
                self.store.save_step(run_id, st)
                self._skip_dependents(run, step_id)
            else:
                st.revisions += 1
                st.feedback = feedback
                st.status = StepStatus.PENDING
                self.store.save_step(run_id, st)
        return self.advance(run_id)

    def cancel(self, run_id: str, by: str) -> RunStatus:
        run = self.runs[run_id]
        for st in run.steps.values():
            if st.status not in TERMINAL_STEP:
                st.status = StepStatus.SKIPPED
                self.store.save_step(run_id, st)
        run.status = RunStatus.CANCELLED
        self.store.set_run_status(run_id, run.status.value)
        self.store.audit(run_id, "run_cancelled", {"by": by})
        return run.status

    # -- helpers --------------------------------------------------------
    def _persist(self, run: RunState, st, event: str, payload: dict) -> None:
        self.store.save_step(run.run_id, st)
        self.store.audit(run.run_id, event, {"step": st.step_id, **payload})

    def metrics(self, run_id: str) -> dict:
        run = self.runs[run_id]
        steps = list(run.steps.values())
        confs = [s.confidence for s in steps if s.confidence is not None]
        return {
            "status": run.status.value,
            "steps": len(steps),
            "succeeded": sum(s.status is StepStatus.SUCCEEDED for s in steps),
            "auto_approved": sum(s.reviewed_by == "policy:auto"
                                 for s in steps),
            "human_approved": sum(bool(s.reviewed_by)
                                  and s.reviewed_by != "policy:auto"
                                  and s.status is StepStatus.SUCCEEDED
                                  for s in steps),
            "revisions": sum(s.revisions for s in steps),
            "rejected": sum(s.status is StepStatus.REJECTED for s in steps),
            "skipped": sum(s.status is StepStatus.SKIPPED for s in steps),
            "avg_confidence": round(sum(confs) / len(confs), 3) if confs else None,
            "audit_events": len(self.store.audit_rows(run_id)),
            "audit_chain_valid": self.store.verify_chain(),
        }
