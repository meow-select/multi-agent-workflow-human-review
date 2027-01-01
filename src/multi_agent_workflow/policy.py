"""Review-gate policy: decide which agent outputs a human must approve.

Human attention is the scarce resource, so the gate is risk-based rather
than reviewing everything: high-risk steps and low-confidence outputs are
escalated, routine work auto-approves with the decision recorded in the
audit log. A step can always force review on or off explicitly.
"""
from __future__ import annotations

from dataclasses import dataclass

from .models import AgentResult, Risk, StepDef


@dataclass(frozen=True)
class GateDecision:
    needs_human: bool
    reason: str


@dataclass(frozen=True)
class ReviewPolicy:
    confidence_threshold: float = 0.75
    review_medium_risk: bool = False

    def decide(self, step: StepDef, result: AgentResult) -> GateDecision:
        if step.requires_review is True:
            return GateDecision(True, "step requires review")
        if step.requires_review is False:
            return GateDecision(False, "step opts out of review")
        if step.risk is Risk.HIGH:
            return GateDecision(True, "high-risk step")
        if result.confidence < self.confidence_threshold:
            return GateDecision(
                True,
                f"confidence {result.confidence:.2f} below "
                f"threshold {self.confidence_threshold:.2f}")
        if step.risk is Risk.MEDIUM and self.review_medium_risk:
            return GateDecision(True, "medium-risk step (policy)")
        return GateDecision(False, "low risk, confidence ok")
