"""Hard validation around candidate assets and human governance decisions."""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from invst.application.ids import canonical_digest
from invst.application.ports import CanonicalRepository
from invst.contracts.enums import ErrorScope
from invst.contracts.governance import (
    CandidateWorkingCopyRef,
    HumanWaitInterrupt,
    ReviewDisplayRefs,
    ReviewSessionRef,
    SubmitReviewDecisionsRequest,
    SubmitReviewDecisionsResult,
)
from invst.contracts.skills import CapabilityAdaptationOutput
from invst.domain.failure import DomainFailure


class CandidateOnboardingService:
    def __init__(self, repository: CanonicalRepository) -> None:
        self._repository = repository

    def put_candidate(
        self,
        *,
        deployment_id: UUID,
        data_source_instance_id: UUID,
        invocation_id: UUID,
        output: CapabilityAdaptationOutput,
        readonly_capabilities: frozenset[str],
    ) -> CandidateWorkingCopyRef:
        self._validate(output, readonly_capabilities)
        adapter: dict[str, Any] = {
            "capability_interpretations": [
                item.model_dump(mode="json") for item in output.capability_interpretations
            ],
            "field_semantics": [item.model_dump(mode="json") for item in output.field_semantics],
            "query_recipes": [item.model_dump(mode="json") for item in output.query_recipes],
        }
        strategy = output.strategy_draft.model_dump(mode="json")
        combination = {
            "capability_snapshot_ref": str(output.capability_snapshot_ref),
            "recipe_refs": [item.recipe_ref for item in output.query_recipes],
        }
        content_digest = canonical_digest(
            {"adapter": adapter, "strategy": strategy, "combination": combination}
        )
        row = self._repository.put_candidate_working_copy(
            deployment_id=deployment_id,
            data_source_instance_id=data_source_instance_id,
            capability_snapshot_id=output.capability_snapshot_ref,
            expected_base_digest=output.base_candidate_digest,
            adapter=adapter,
            strategy=strategy,
            combination=combination,
            content_digest=content_digest,
            invocation_id=invocation_id,
        )
        return CandidateWorkingCopyRef.model_validate(row)

    @staticmethod
    def _validate(
        output: CapabilityAdaptationOutput, readonly_capabilities: frozenset[str]
    ) -> None:
        if output.recommended_action != "SAVE_CANDIDATE":
            raise DomainFailure(
                ErrorScope.ACTION_LOCAL,
                "CANDIDATE_NOT_READY",
                "Adaptation output does not recommend a candidate",
            )
        declared = {
            item.capability_ref
            for item in output.capability_interpretations
            if item.read_only_assessment == "DECLARED_READ_ONLY"
        }
        safe = declared & readonly_capabilities
        if not output.query_recipes:
            raise DomainFailure(
                ErrorScope.ACTION_LOCAL,
                "CANDIDATE_RECIPE_MISSING",
                "Candidate has no declarative query recipe",
            )
        for recipe in output.query_recipes:
            if recipe.tool_ref not in safe or recipe.fixed_constraints.get("read_only") is not True:
                raise DomainFailure(
                    ErrorScope.CAPABILITY_SCOPED,
                    "READ_ONLY_NOT_PROVABLE",
                    "Every candidate recipe must map to a proven read-only capability",
                )
        if any(item.blocks for item in output.unresolved_items):
            raise DomainFailure(
                ErrorScope.ACTION_LOCAL,
                "CANDIDATE_HAS_BLOCKERS",
                "Blocking adaptation uncertainty must be resolved before save",
            )


class ReviewService:
    def __init__(self, repository: CanonicalRepository) -> None:
        self._repository = repository

    def prepare(
        self,
        *,
        case_id: UUID,
        proof_id: UUID,
        candidate_id: UUID,
        candidate_digest: str,
        display_refs: ReviewDisplayRefs,
        effect_key: str,
    ) -> ReviewSessionRef:
        row = self._repository.prepare_review(
            case_id=case_id,
            proof_id=proof_id,
            candidate_id=candidate_id,
            candidate_digest=candidate_digest,
            display_refs=display_refs.model_dump(mode="json"),
            effect_key=effect_key,
        )
        return ReviewSessionRef.model_validate(row)

    def submit(self, request: SubmitReviewDecisionsRequest) -> SubmitReviewDecisionsResult:
        row = self._repository.submit_review_decisions(request.model_dump(mode="python"))
        return SubmitReviewDecisionsResult.model_validate(row)

    @staticmethod
    def human_wait_interrupt(review: ReviewSessionRef) -> HumanWaitInterrupt:
        return HumanWaitInterrupt(
            case_id=review.case_id,
            review_session_id=review.review_session_id,
            state_version=review.state_version,
        )

    def revoke_asset(
        self, asset_bundle_version_id: UUID, *, actor_id: str, reason: str, effect_key: str
    ) -> None:
        self._repository.revoke_asset_version(
            asset_bundle_version_id,
            actor_id=actor_id,
            reason=reason,
            effect_key=effect_key,
        )

    def load_approved_asset(self, deployment_id: UUID) -> Mapping[str, Any] | None:
        return self._repository.load_approved_asset(deployment_id)
