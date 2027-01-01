"""Core data models: workflow definitions, step/run states, review decisions."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum


class Risk(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class StepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_REVIEW = "waiting_review"
    SUCCEEDED = "succeeded"
    REJECTED = "rejected"
    FAILED = "failed"
    SKIPPED = "skipped"


class RunStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_REVIEW = "waiting_review"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Decision(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"
    REQUEST_CHANGES = "request_changes"


TERMINAL_STEP = {StepStatus.SUCCEEDED, StepStatus.REJECTED,
                 StepStatus.FAILED, StepStatus.SKIPPED}


@dataclass(frozen=True)
class StepDef:
    """One node in the workflow DAG, executed by one agent role."""
    id: str
    agent: str                       # role name, e.g. "planner"
    depends_on: tuple[str, ...] = ()
    risk: Risk = Risk.LOW
    requires_review: bool | None = None   # None = let policy decide
    max_revisions: int = 2           # human request-changes loops allowed

    def __post_init__(self):
        if not self.id or not self.agent:
            raise ValueError("step id and agent are required")
        if self.max_revisions < 0:
            raise ValueError("max_revisions must be >= 0")


@dataclass(frozen=True)
class WorkflowDef:
    name: str
    steps: tuple[StepDef, ...]

    def validate(self) -> None:
        ids = [s.id for s in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate step ids")
        known = set(ids)
        for s in self.steps:
            for dep in s.depends_on:
                if dep not in known:
                    raise ValueError(f"step {s.id!r} depends on unknown {dep!r}")
                if dep == s.id:
                    raise ValueError(f"step {s.id!r} depends on itself")
        self.layers()  # raises on cycle

    def layers(self) -> list[list[StepDef]]:
        """Topological layers; steps in one layer are independent."""
        done: set[str] = set()
        remaining = list(self.steps)
        out: list[list[StepDef]] = []
        while remaining:
            ready = [s for s in remaining
                     if all(d in done for d in s.depends_on)]
            if not ready:
                raise ValueError("workflow contains a cycle")
            out.append(ready)
            done.update(s.id for s in ready)
            remaining = [s for s in remaining if s not in ready]
        return out

    def step(self, step_id: str) -> StepDef:
        for s in self.steps:
            if s.id == step_id:
                return s
        raise KeyError(step_id)

    def dependents(self, step_id: str) -> list[str]:
        """All transitive dependents of a step (for skip propagation)."""
        seen: list[str] = []
        frontier = [step_id]
        while frontier:
            cur = frontier.pop()
            for s in self.steps:
                if cur in s.depends_on and s.id not in seen:
                    seen.append(s.id)
                    frontier.append(s.id)
        return seen

    def content_hash(self, goal: str) -> str:
        payload = json.dumps(
            {"name": self.name, "goal": goal,
             "steps": [{"id": s.id, "agent": s.agent,
                        "depends_on": list(s.depends_on),
                        "risk": s.risk.value,
                        "requires_review": s.requires_review,
                        "max_revisions": s.max_revisions}
                       for s in self.steps]},
            sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode()).hexdigest()


@dataclass
class AgentResult:
    output: str
    confidence: float                # 0..1, agent self-assessment
    notes: str = ""

    def __post_init__(self):
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be in [0, 1]")


@dataclass
class StepState:
    step_id: str
    status: StepStatus = StepStatus.PENDING
    output: str = ""
    confidence: float | None = None
    revisions: int = 0
    feedback: str = ""               # latest human feedback, fed back to agent
    reviewed_by: str = ""            # "policy:auto" or a human reviewer id
    error: str = ""


@dataclass
class RunState:
    run_id: str
    workflow: WorkflowDef
    goal: str
    status: RunStatus = RunStatus.PENDING
    steps: dict[str, StepState] = field(default_factory=dict)

    def __post_init__(self):
        if not self.steps:
            self.steps = {s.id: StepState(s.id) for s in self.workflow.steps}
