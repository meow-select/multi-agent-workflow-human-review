# multi-agent-workflow-human-review

A dependency-free **multi-agent workflow engine with human-in-the-loop
review gates**: specialised agents (planner, researcher, writer, critic,
publisher) execute a dependency DAG, routine outputs auto-approve under a
risk-based policy, and high-risk or low-confidence outputs pause the run
until a human approves, rejects, or sends them back for revision.

No LLM, queue, or web framework required to run it. Agents are
deterministic stand-ins behind a one-method interface, so swapping in a
real LLM agent touches one class; the engine, gates, and audit trail are
the product.

## Architecture

```mermaid
flowchart LR
    G[Goal] --> E[Workflow engine<br/>DAG scheduler]
    E --> A1[planner]
    A1 --> A2[researcher]
    A2 --> A3[writer]
    A3 --> A4[critic]
    A4 --> A5[publisher]
    A1 & A2 & A3 & A4 & A5 --> P{Review policy<br/>risk · confidence}
    P -->|low risk, confident| OK[Auto-approve<br/>recorded as policy:auto]
    P -->|high risk / low confidence| H[Human reviewer]
    H -->|approve| OK
    H -->|request changes<br/>+ feedback| E
    H -->|reject| X[Dependents skipped<br/>run fails]
    E --> S[(SQLite store<br/>runs · steps)]
    E --> L[(Audit log<br/>hash-chained)]
```

## Design decisions

- **Review by risk, not by default.** Human attention is the scarce
  resource. The policy escalates only high-risk steps (e.g. publishing),
  outputs below a confidence threshold, and steps that explicitly opt in;
  everything else auto-approves with the reason recorded. A step can also
  force review off. Medium-risk escalation is a policy flag.
- **Revisions go back to the human.** `request_changes` re-runs the agent
  with the reviewer's feedback in context, and the revised output is
  re-gated to a human even if it would now auto-approve — the person who
  asked for the fix verifies the fix. Revision loops are capped per step;
  hitting the cap fails the step instead of looping forever.
- **Reject propagates, independence survives.** Rejecting (or failing) a
  step skips its transitive dependents but lets independent branches
  finish, so one bad branch does not waste completed work elsewhere.
- **Pause and resume, don't block.** `advance()` runs everything it can
  and returns `waiting_review` when blocked on a human. State is persisted
  in SQLite, so a reviewer answering hours later resumes the same run.
- **Hash-chained audit log.** Every submission, gate decision, and human
  verdict (including the exact output the reviewer saw) appends an event
  whose hash covers the previous event. Editing or deleting history breaks
  `verify_chain()` — "who approved this, and what did they see?" always
  has a tamper-evident answer.
- **Idempotent submission.** A run's content hash covers workflow + goal;
  resubmitting the same work returns the existing run instead of paying
  for the agents twice.
- **Agent failures are data, not crashes.** An exception or a missing
  agent role fails that step (dependents skipped) and is recorded; the
  engine keeps scheduling the rest.

## Quickstart

```bash
pip install -e .            # or just use PYTHONPATH=src
multi-agent-workflow demo   # scripted reviewer: 2 revisions, then approvals
multi-agent-workflow validate examples/content-production.json
multi-agent-workflow run examples/content-production.json \
    --goal "Write a launch post"            # pauses at the publish gate
```

```
run 2c15fcd99f98: waiting_review
reviewer: request changes on 'draft'
reviewer: approve 'draft'
reviewer: request changes on 'publish'
reviewer: approve 'publish'
final: succeeded
  plan       succeeded       conf=0.795 rev=0 by=policy:auto
  research   succeeded       conf=0.885 rev=0 by=policy:auto
  draft      succeeded       conf=0.99  rev=1 by=demo-human
  critique   succeeded       conf=0.896 rev=0 by=policy:auto
  publish    succeeded       conf=0.674 rev=1 by=demo-human
{ "status": "succeeded", "succeeded": 5, "auto_approved": 3,
  "human_approved": 2, "revisions": 2, "audit_events": 12,
  "audit_chain_valid": true, ... }
```

Note the split the policy produces: planning/research/critique flow
through untouched, while the draft (low confidence) and publish
(high risk) consume human attention — exactly the two decisions a person
should own.

## Using it as a library

```python
from multi_agent_workflow import (Decision, Risk, StepDef, WorkflowDef,
                                  WorkflowEngine)

wf = WorkflowDef("content-production", (
    StepDef("plan", "planner"),
    StepDef("draft", "writer", depends_on=("plan",), risk=Risk.MEDIUM),
    StepDef("publish", "publisher", depends_on=("draft",), risk=Risk.HIGH),
))
engine = WorkflowEngine()                 # pass agents={...} for real LLMs
run_id, _ = engine.submit(wf, "Write a launch post")
engine.advance(run_id)                    # -> waiting_review at publish
engine.review(run_id, "publish", Decision.APPROVE, reviewer="alice")
print(engine.metrics(run_id))
```

A real agent is any object with
`run(step, goal, context, feedback) -> AgentResult(output, confidence)`,
where `context` maps upstream step ids to their approved outputs.

## Tests

```bash
pip install pytest && python -m pytest -q   # 17 tests
```

Covered: gate policy (risk/confidence/overrides), revision loop and its
cap, reject/skip propagation, deduplication, agent failure isolation,
cancellation, DAG validation (cycle/unknown/duplicate), audit-chain
tamper detection, and the CLI demo/validate/run paths.

## Layout

```
src/multi_agent_workflow/
  models.py   workflow/step/run states, DAG validation, content hash
  agents.py   agent protocol + deterministic built-in roles
  policy.py   risk/confidence review-gate policy
  engine.py   scheduler, review handling, metrics
  store.py    SQLite persistence + hash-chained audit log
  cli.py      demo / validate / run
examples/content-production.json
tests/
```

## License

MIT
