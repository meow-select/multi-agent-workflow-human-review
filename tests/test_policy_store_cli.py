import json

from multi_agent_workflow import ReviewPolicy, Risk, StepDef
from multi_agent_workflow.cli import main
from multi_agent_workflow.models import AgentResult
from multi_agent_workflow.store import Store


def decide(step, conf=0.9, **policy_kw):
    return ReviewPolicy(**policy_kw).decide(step, AgentResult("out", conf))


def test_policy_escalates_high_risk_and_low_confidence():
    assert decide(StepDef("a", "publisher", risk=Risk.HIGH)).needs_human
    assert decide(StepDef("a", "writer"), conf=0.5).needs_human
    assert not decide(StepDef("a", "writer"), conf=0.9).needs_human


def test_policy_explicit_flags_override_risk():
    assert decide(StepDef("a", "writer", requires_review=True)).needs_human
    assert not decide(StepDef("a", "publisher", risk=Risk.HIGH,
                              requires_review=False)).needs_human


def test_policy_medium_risk_opt_in():
    step = StepDef("a", "writer", risk=Risk.MEDIUM)
    assert not decide(step).needs_human
    assert decide(step, review_medium_risk=True).needs_human


def test_audit_chain_detects_tampering():
    store = Store()
    store.audit("r1", "run_submitted", {"goal": "x"})
    store.audit("r1", "review_decision", {"step": "a", "decision": "approve"})
    assert store.verify_chain()
    store.db.execute("UPDATE audit SET payload=? WHERE seq=2",
                     (json.dumps({"step": "a", "decision": "reject"}),))
    store.db.commit()
    assert not store.verify_chain()


def test_cli_demo_and_validate(capsys, tmp_path):
    assert main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "final: succeeded" in out and "audit_chain_valid" in out

    wf_file = tmp_path / "wf.json"
    wf_file.write_text(json.dumps({"name": "w", "steps": [
        {"id": "a", "agent": "planner"},
        {"id": "b", "agent": "publisher", "depends_on": ["a"],
         "risk": "high"}]}))
    assert main(["validate", str(wf_file)]) == 0
    assert "2 layers" in capsys.readouterr().out


def test_cli_run_pauses_without_auto_approve(capsys, tmp_path):
    wf_file = tmp_path / "wf.json"
    wf_file.write_text(json.dumps({"name": "w", "steps": [
        {"id": "publish", "agent": "publisher", "risk": "high"}]}))
    assert main(["run", str(wf_file), "--goal", "ship it"]) == 0
    out = capsys.readouterr().out
    assert "waiting on human review" in out

    assert main(["run", str(wf_file), "--goal", "ship it",
                 "--auto-approve"]) == 0
    assert "final: succeeded" in capsys.readouterr().out
