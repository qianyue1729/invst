"""Reference ORC-01 server/client with a closed declarative transform set."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast
from uuid import UUID, uuid5

from invst.application.ids import canonical_digest
from invst.application.ports import CanonicalRepository
from invst.contracts.compiler import (
    CollectionScope,
    CompiledQueryPlan,
    EstimatedUsage,
    ExpectedResultContract,
    IntentCompilerRequest,
    IntentCompilerResponse,
    IntentRefinement,
    IntentRefinementFeedback,
    QueryPlan,
    ReadOnlyProof,
    RefinementViolation,
)
from invst.contracts.skills.planning import InvestigationIntent
from invst.domain.query.monotonicity import compare_intents

PLAN_NAMESPACE = UUID("f90fe084-f867-5bb2-836f-a7a122986ace")
RefinementCode = Literal[
    "BUDGET_CALLS",
    "BUDGET_ROWS",
    "BUDGET_COST",
    "TIME_WINDOW",
    "PERMISSION",
    "RETENTION",
    "CAPABILITY_UNMAPPED",
    "SCHEMA_DRIFT",
    "UNCOMPILABLE",
    "NON_MONOTONIC_REFINEMENT",
]
RefinementDimension = Literal["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE", "CAPABILITY"]
NarrowingDimension = Literal["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE"]


@dataclass(frozen=True, slots=True)
class BudgetView:
    calls_remaining: int
    rows_remaining: int
    bytes_remaining: int
    cost_units_remaining: int


@dataclass(frozen=True, slots=True)
class DeclarativeQueryRecipe:
    relation_or_activity: str
    capability_ref: str
    schema_fingerprint: str
    declaration_ref: str
    result_schema_ref: str
    fixed_arguments: Mapping[str, str | int | bool]
    max_results: int
    bytes_per_row: int = 1024
    cost_units_per_call: int = 1


class ReferenceIntentCompiler:
    """Compile only exact recipes; no expressions, templates, or executable code."""

    def __init__(
        self,
        recipes: Mapping[str, DeclarativeQueryRecipe],
        budget_resolver: Callable[[str], BudgetView],
        intent_resolver: Callable[[UUID], tuple[InvestigationIntent, int] | None] | None = None,
    ) -> None:
        self._recipes = dict(recipes)
        self._budget_resolver = budget_resolver
        self._intent_resolver = intent_resolver or (lambda _intent_ref: None)

    def compile(self, request: IntentCompilerRequest) -> IntentCompilerResponse:
        recipe = self._recipes.get(request.intent.relation_or_activity)
        if recipe is None:
            return self._refinement(request, "CAPABILITY_UNMAPPED", "CAPABILITY", {}, {})
        max_results = recipe.max_results
        parent_ref = request.parent_intent_and_feedback.intent_ref
        if parent_ref is not None:
            parent = self._intent_resolver(parent_ref)
            if parent is None:
                return self._refinement(request, "UNCOMPILABLE", "CAPABILITY", {}, {})
            comparison = compare_intents(
                parent[0],
                request.intent,
                parent_max_results=parent[1],
                child_max_results=max_results,
            )
            if not comparison.monotonic:
                dimension = cast(
                    RefinementDimension,
                    next(iter(sorted(item.value for item in comparison.widened)), "RESULT_SCALE"),
                )
                return self._refinement(
                    request,
                    "NON_MONOTONIC_REFINEMENT",
                    dimension,
                    {"intent_ref": str(request.intent_ref)},
                    {"parent_intent_ref": str(parent_ref)},
                )

        fields = sorted(set(request.intent.expected_evidence_types))
        entities = sorted(
            {
                f"{item.entity_type.value}:{item.canonical_value}"
                for item in request.intent.target_entities
            }
        )
        usage = EstimatedUsage(
            calls=1,
            rows=max_results,
            bytes=max_results * recipe.bytes_per_row,
            cost_units=recipe.cost_units_per_call,
        )
        budget = self._budget_resolver(request.budget_view_ref)
        over = self._first_exceeded(usage, budget)
        if over is not None:
            code, dimension, requested, allowed = over
            return self._refinement(request, code, dimension, requested, allowed)

        scope = CollectionScope(
            entities=entities,
            start=request.intent.time_semantics.start.isoformat(),
            end=request.intent.time_semantics.end.isoformat(),
            fields=fields,
            max_results=max_results,
        )
        arguments: dict[str, Any] = dict(recipe.fixed_arguments)
        arguments.update(
            {
                "entities": entities,
                "start": scope.start,
                "end": scope.end,
                "fields": fields,
                "max_results": max_results,
            }
        )
        digest_input = {
            "intent_ref": str(request.intent_ref),
            "capability_ref": recipe.capability_ref,
            "schema_fingerprint": recipe.schema_fingerprint,
            "arguments": arguments,
            "collection_scope": scope.model_dump(mode="json"),
            "estimated_usage": usage.model_dump(mode="json"),
            "asset": request.asset_ref.model_dump(mode="json"),
        }
        plan_digest = canonical_digest(digest_input)
        plan = QueryPlan(
            plan_id=uuid5(PLAN_NAMESPACE, plan_digest),
            intent_ref=request.intent_ref,
            asset_ref=request.asset_ref,
            capability_ref=recipe.capability_ref,
            schema_fingerprint=recipe.schema_fingerprint,
            read_only_proof=ReadOnlyProof(declaration_ref=recipe.declaration_ref),
            arguments=arguments,
            collection_scope=scope,
            expected_result_contract=ExpectedResultContract(
                record_paths=["$[*]"], schema_ref=recipe.result_schema_ref
            ),
            estimated_usage=usage,
            plan_digest=plan_digest,
        )
        return IntentCompilerResponse(root=CompiledQueryPlan(query_plan=plan))

    @staticmethod
    def _first_exceeded(
        usage: EstimatedUsage, budget: BudgetView
    ) -> tuple[
        RefinementCode,
        RefinementDimension,
        dict[str, Any],
        dict[str, Any],
    ] | None:
        checks: tuple[tuple[RefinementCode, RefinementDimension, int, int], ...] = (
            ("BUDGET_CALLS", "RESULT_SCALE", usage.calls, budget.calls_remaining),
            ("BUDGET_ROWS", "RESULT_SCALE", usage.rows, budget.rows_remaining),
            ("BUDGET_ROWS", "RESULT_SCALE", usage.bytes, budget.bytes_remaining),
            ("BUDGET_COST", "RESULT_SCALE", usage.cost_units, budget.cost_units_remaining),
        )
        for code, dimension, requested, allowed in checks:
            if requested > allowed:
                return code, dimension, {"amount": requested}, {"amount": allowed}
        return None

    @staticmethod
    def _refinement(
        request: IntentCompilerRequest,
        code: RefinementCode,
        dimension: RefinementDimension,
        requested: dict[str, Any],
        allowed: dict[str, Any],
    ) -> IntentCompilerResponse:
        feedback_digest = canonical_digest(
            [str(request.intent_ref), code, dimension, requested, allowed]
        )
        required_narrowing: list[NarrowingDimension] = []
        if dimension != "CAPABILITY":
            required_narrowing = [cast(NarrowingDimension, dimension)]
        feedback = IntentRefinement(
            feedback_id=uuid5(PLAN_NAMESPACE, feedback_digest),
            intent_ref=request.intent_ref,
            code=code,
            violations=[
                RefinementViolation(
                    dimension=dimension,
                    requested=requested,
                    allowed=allowed,
                )
            ],
            required_narrowing=required_narrowing,
            must_not_widen=["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE"],
            parent_comparison_digest=feedback_digest,
            attempt_index=1,
        )
        return IntentCompilerResponse(root=IntentRefinementFeedback(feedback=feedback))


class InProcessIntentCompilerClient:
    """MCP-shaped boundary that round-trips JSON even when colocated in tests."""

    def __init__(self, server: ReferenceIntentCompiler) -> None:
        self._server = server

    def compile(self, request: IntentCompilerRequest) -> IntentCompilerResponse:
        wire_request = IntentCompilerRequest.model_validate_json(request.model_dump_json())
        wire_response = self._server.compile(wire_request)
        return IntentCompilerResponse.model_validate_json(wire_response.model_dump_json())


class IntentPlanningService:
    """Create an Action only after the compiler returns an admitted plan."""

    def __init__(
        self,
        compiler: InProcessIntentCompilerClient,
        repository: CanonicalRepository,
    ) -> None:
        self._compiler = compiler
        self._repository = repository

    def plan(self, activation_id: UUID, request: IntentCompilerRequest) -> IntentCompilerResponse:
        response = self._compiler.compile(request)
        if isinstance(response.root, CompiledQueryPlan):
            self._repository.plan_query(
                activation_id,
                response.root.query_plan.model_dump(mode="json"),
            )
        return response
