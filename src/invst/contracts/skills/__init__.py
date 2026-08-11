"""Canonical contracts for the four semantic phases."""

from invst.contracts.skills.adaptation import CapabilityAdaptationOutput
from invst.contracts.skills.common import (
    ActivationFinal,
    PhaseInvocationContext,
    RuntimeTaskEnvelope,
)
from invst.contracts.skills.conclusion import CaseConclusionOutput
from invst.contracts.skills.evidence import EvidenceReviewOutput
from invst.contracts.skills.planning import FrontierPlanningOutput

__all__ = [
    "ActivationFinal",
    "CapabilityAdaptationOutput",
    "CaseConclusionOutput",
    "EvidenceReviewOutput",
    "FrontierPlanningOutput",
    "PhaseInvocationContext",
    "RuntimeTaskEnvelope",
]
