import pytest

from multi_agent_workflow import (Decision, Risk, RunStatus, StepDef,
                                  StepStatus, WorkflowDef, WorkflowEngine)
from multi_agent_workflow.cli import content_workflow
from multi_agent_workflow.models import AgentResult


def approve_all(engine, run_id):
    status = engine.advance(run_id)
    while status is RunStatus.WAITING_REVIEW:
        for sid in engine.pending_reviews(run_id):
            status = engine.review(run_id, sid, Decision.APPROVE, "alice")
    return status


def test_demo_workflow_completes_with_human_gate_on_publish():
    engine = WorkflowEngine()
    run_id, dedup = engine.submit(content_workflow(), "launch post")
    assert not dedup
    status = engine.advance(run_id)
    # publish is high-risk: it must pause for a human even if all else passes
    while status is RunStatus.WAITING_REVIEW:
        pending = engine.pending_reviews(run_id)
        if pending == ["publish"]:
            break
        for sid in pending:
            status = engine.review(run_id, sid, Decision.APPROVE, "alice")
    assert engine.runs[run_id].steps["publish"].status is StepStatus.WAITING_REVIEW
    assert approve_all(engine, run_id) is RunStatus.SUCCEEDED
    m = engine.metrics(run_id)
    assert m["succeeded"] == 5 and m["audit_chain_valid"]


def test_request_changes_reruns_agent_with_feedback():
    engine = WorkflowEngine()
    wf = WorkflowDef("w", (StepDef("draft", "writer", requires_review=True),))
    run_id, _ = engine.submit(wf, "goal")
    assert engine.advance(run_id) is RunStatus.WAITING_REVIEW
    status = engine.review(run_id, "draft", Decision.REQUEST_CHANGES,
                           "bob", feedback="shorter please")
    st = engine.runs[run_id].steps["draft"]
    assert status is RunStatus.WAITING_REVIEW       # revised output re-gated
    assert st.revisions == 1 and "shorter please" in st.output
    assert engine.review(run_id, "draft", Decision.APPROVE, "bob") \
        is RunStatus.SUCCEEDED


def test_revision_limit_fails_step_and_skips_dependents():
    engine = WorkflowEngine()
    wf = WorkflowDef("w", (
        StepDef("a", "writer", requires_review=True, max_revisions=1),
        StepDef("b", "publisher", depends_on=("a",)),
    ))
    run_id, _ = engine.submit(wf, "goal")
    engine.advance(run_id)
    engine.review(run_id, "a", Decision.REQUEST_CHANGES, "bob", "again")
    status = engine.review(run_id, "a", Decision.REQUEST_CHANGES, "bob", "again")
    run = engine.runs[run_id]
    assert status is RunStatus.FAILED
    assert run.steps["a"].status is StepStatus.FAILED
    assert run.steps["b"].status is StepStatus.SKIPPED


def test_reject_skips_dependents_but_not_independent_branches():
    engine = WorkflowEngine()
    wf = WorkflowDef("w", (
        StepDef("a", "writer", requires_review=True),
        StepDef("b", "publisher", depends_on=("a",)),
        StepDef("c", "researcher", requires_review=False),
    ))
    run_id, _ = engine.submit(wf, "goal")
    engine.advance(run_id)
    status = engine.review(run_id, "a", Decision.REJECT, "bob", "off-brief")
    run = engine.runs[run_id]
    assert status is RunStatus.FAILED
    assert run.steps["b"].status is StepStatus.SKIPPED
    assert run.steps["c"].status in (StepStatus.SUCCEEDED,
                                     StepStatus.WAITING_REVIEW)


def test_duplicate_submission_is_deduplicated():
    engine = WorkflowEngine()
    wf = content_workflow()
    first, _ = engine.submit(wf, "same goal")
    second, dedup = engine.submit(wf, "same goal")
    assert dedup and first == second


def test_agent_exception_fails_step_not_engine():
    class Boom:
        def run(self, *a, **k):
            raise RuntimeError("model unavailable")

    engine = WorkflowEngine(agents={"writer": Boom()})
    wf = WorkflowDef("w", (StepDef("a", "writer"),
                           StepDef("b", "writer", depends_on=("a",))))
    run_id, _ = engine.submit(wf, "goal")
    assert engine.advance(run_id) is RunStatus.FAILED
    assert "model unavailable" in engine.runs[run_id].steps["a"].error


def test_missing_agent_and_review_of_non_waiting_step():
    engine = WorkflowEngine(agents={})
    wf = WorkflowDef("w", (StepDef("a", "ghost"),))
    run_id, _ = engine.submit(wf, "goal")
    assert engine.advance(run_id) is RunStatus.FAILED
    with pytest.raises(ValueError):
        engine.review(run_id, "a", Decision.APPROVE, "bob")


def test_cancel_skips_unfinished_steps():
    engine = WorkflowEngine()
    run_id, _ = engine.submit(content_workflow(), "goal")
    engine.advance(run_id)
    assert engine.cancel(run_id, by="alice") is RunStatus.CANCELLED
    assert all(s.status not in (StepStatus.PENDING, StepStatus.WAITING_REVIEW)
               for s in engine.runs[run_id].steps.values())


def test_workflow_validation_rejects_cycle_unknown_and_duplicate():
    with pytest.raises(ValueError):
        WorkflowDef("w", (StepDef("a", "writer", depends_on=("b",)),
                          StepDef("b", "writer", depends_on=("a",)))).validate()
    with pytest.raises(ValueError):
        WorkflowDef("w", (StepDef("a", "writer", depends_on=("nope",)),)).validate()
    with pytest.raises(ValueError):
        WorkflowDef("w", (StepDef("a", "writer"),
                          StepDef("a", "writer"))).validate()


def test_layers_group_independent_steps():
    wf = WorkflowDef("w", (
        StepDef("a", "planner"),
        StepDef("b", "researcher", depends_on=("a",)),
        StepDef("c", "researcher", depends_on=("a",)),
        StepDef("d", "writer", depends_on=("b", "c")),
    ))
    assert [[s.id for s in layer] for layer in wf.layers()] == \
        [["a"], ["b", "c"], ["d"]]


def test_confidence_bounds_enforced():
    with pytest.raises(ValueError):
        AgentResult("x", 1.5)
