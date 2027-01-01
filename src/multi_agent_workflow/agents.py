"""Agent interface plus deterministic built-in agents.

An agent is anything with ``run(step, goal, context, feedback)`` returning
an :class:`AgentResult`. The built-ins are deterministic stand-ins (no LLM,
no network) so the workflow engine, review gates and audit trail can be
tested end to end; swapping in a real LLM agent touches one class.
``context`` maps upstream step ids to their approved outputs.
"""
from __future__ import annotations

import hashlib
from typing import Protocol

from .models import AgentResult, StepDef


class Agent(Protocol):
    def run(self, step: StepDef, goal: str, context: dict[str, str],
            feedback: str = "") -> AgentResult: ...


def _confidence(seed: str, lo: float = 0.55, hi: float = 0.97) -> float:
    """Deterministic pseudo-confidence derived from the output content."""
    h = int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16)
    return round(lo + (h % 1000) / 1000 * (hi - lo), 3)


class TemplateAgent:
    """Generic role agent: summarises goal + upstream outputs + feedback."""

    def __init__(self, role: str, template: str):
        self.role = role
        self.template = template

    def run(self, step: StepDef, goal: str, context: dict[str, str],
            feedback: str = "") -> AgentResult:
        upstream = "; ".join(f"{k}: {v}" for k, v in sorted(context.items()))
        output = self.template.format(goal=goal, upstream=upstream or "-")
        if feedback:
            # A revision must visibly address the reviewer's feedback.
            output += f" [revised per feedback: {feedback}]"
        conf = _confidence(output)
        if feedback:
            conf = round(min(0.99, conf + 0.1), 3)  # revisions are better
        return AgentResult(output=output, confidence=conf,
                           notes=f"{self.role} over {len(context)} inputs")


def default_agents() -> dict[str, Agent]:
    return {
        "planner": TemplateAgent(
            "planner", "Plan for '{goal}': scope, milestones, risks."),
        "researcher": TemplateAgent(
            "researcher", "Findings for '{goal}' based on {upstream}."),
        "writer": TemplateAgent(
            "writer", "Draft for '{goal}' using {upstream}."),
        "critic": TemplateAgent(
            "critic", "Critique of {upstream} against goal '{goal}'."),
        "publisher": TemplateAgent(
            "publisher", "Publish package for '{goal}' from {upstream}."),
    }
