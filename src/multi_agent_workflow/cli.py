"""CLI: demo (scripted human reviewer), validate, and run a JSON workflow."""
from __future__ import annotations

import argparse
import json
import sys

from .engine import WorkflowEngine
from .models import Decision, Risk, RunStatus, StepDef, WorkflowDef
from .store import Store


def content_workflow() -> WorkflowDef:
    """Example: multi-agent content production with two human gates."""
    return WorkflowDef("content-production", (
        StepDef("plan", "planner"),
        StepDef("research", "researcher", depends_on=("plan",)),
        StepDef("draft", "writer", depends_on=("research",),
                risk=Risk.MEDIUM),
        StepDef("critique", "critic", depends_on=("draft",)),
        StepDef("publish", "publisher", depends_on=("critique",),
                risk=Risk.HIGH),          # publishing always needs a human
    ))


def workflow_from_json(data: dict) -> WorkflowDef:
    return WorkflowDef(data["name"], tuple(
        StepDef(id=s["id"], agent=s["agent"],
                depends_on=tuple(s.get("depends_on", ())),
                risk=Risk(s.get("risk", "low")),
                requires_review=s.get("requires_review"),
                max_revisions=int(s.get("max_revisions", 2)))
        for s in data["steps"]))


def _report(engine: WorkflowEngine, run_id: str) -> None:
    run = engine.runs[run_id]
    for sid, st in run.steps.items():
        print(f"  {sid:<10} {st.status.value:<15} "
              f"conf={st.confidence} rev={st.revisions} "
              f"by={st.reviewed_by or '-'}")
    print(json.dumps(engine.metrics(run_id), indent=2))


def cmd_demo(_args) -> int:
    engine = WorkflowEngine()
    run_id, _ = engine.submit(content_workflow(),
                              "Write a launch post for a note-taking app")
    status = engine.advance(run_id)
    print(f"run {run_id}: {status.value}")
    # Scripted reviewer: ask for one revision, then approve everything.
    revised: set[str] = set()
    while status is RunStatus.WAITING_REVIEW:
        for step_id in engine.pending_reviews(run_id):
            if step_id not in revised:
                revised.add(step_id)
                print(f"reviewer: request changes on {step_id!r}")
                status = engine.review(
                    run_id, step_id, Decision.REQUEST_CHANGES, "demo-human",
                    feedback="tighten the opening, cite sources")
            else:
                print(f"reviewer: approve {step_id!r}")
                status = engine.review(run_id, step_id, Decision.APPROVE,
                                       "demo-human")
    print(f"final: {status.value}")
    _report(engine, run_id)
    return 0 if status is RunStatus.SUCCEEDED else 1


def cmd_validate(args) -> int:
    with open(args.file, encoding="utf-8") as fh:
        wf = workflow_from_json(json.load(fh))
    wf.validate()
    print(f"{wf.name}: {len(wf.steps)} steps, "
          f"{len(wf.layers())} layers, valid")
    for i, layer in enumerate(wf.layers()):
        print(f"  layer {i}: {[s.id for s in layer]}")
    return 0


def cmd_run(args) -> int:
    with open(args.file, encoding="utf-8") as fh:
        wf = workflow_from_json(json.load(fh))
    engine = WorkflowEngine(store=Store(args.db))
    run_id, dedup = engine.submit(wf, args.goal)
    print(f"run {run_id} deduplicated={dedup}")
    status = engine.advance(run_id)
    while status is RunStatus.WAITING_REVIEW and args.auto_approve:
        for step_id in engine.pending_reviews(run_id):
            print(f"auto-approve {step_id!r} (--auto-approve)")
            status = engine.review(run_id, step_id, Decision.APPROVE,
                                   "cli:auto-approve")
    print(f"final: {status.value}")
    if status is RunStatus.WAITING_REVIEW:
        print(f"waiting on human review: {engine.pending_reviews(run_id)}")
    _report(engine, run_id)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="multi-agent-workflow")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo").set_defaults(fn=cmd_demo)
    v = sub.add_parser("validate")
    v.add_argument("file")
    v.set_defaults(fn=cmd_validate)
    r = sub.add_parser("run")
    r.add_argument("file")
    r.add_argument("--goal", required=True)
    r.add_argument("--db", default=":memory:")
    r.add_argument("--auto-approve", action="store_true",
                   help="approve every gate (for smoke tests, not production)")
    r.set_defaults(fn=cmd_run)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
