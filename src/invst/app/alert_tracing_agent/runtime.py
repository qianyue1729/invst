"""Runtime state, bounded audit and ephemeral raw-data bridge."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from threading import RLock
from typing import Any, Protocol
from uuid import UUID

from invst.application.ids import canonical_digest, new_uuid7
from invst.contracts.enums import SopPhase
from invst.contracts.skills import RuntimeTaskEnvelope


class AgentEvaluationProfile(StrEnum):
    PROVIDER = "provider"
    OFFLINE_REGRESSION = "offline_regression"

    @classmethod
    def parse(cls, value: str) -> "AgentEvaluationProfile":
        try:
            return cls(value.strip().lower())
        except ValueError as error:
            raise ValueError("evaluation_profile must be provider or offline_regression") from error


@dataclass(frozen=True, slots=True)
class CanonicalAgentState:
    case_id: UUID
    activation_id: UUID
    phase: SopPhase
    state_version: int
    commit_id: UUID
    allowed_tool_names: frozenset[str]


class CanonicalStateProvider(Protocol):
    def load(self, case_id: UUID) -> CanonicalAgentState: ...


class HostFinalizationRequested(RuntimeError):
    """Raised when the Gateway has already produced a terminal activation directive."""


class RuntimeEnvelopeBuilder(Protocol):
    def build(
        self, state: CanonicalAgentState, context: "ActivationRuntimeContext"
    ) -> RuntimeTaskEnvelope: ...


@dataclass(slots=True)
class ActivationRuntimeContext:
    case_id: UUID
    activation_id: UUID
    state_provider: CanonicalStateProvider
    model_steps_remaining: int
    tool_calls_remaining: int
    wall_time_ms_remaining: int
    expected_state_version: int | None = None
    pending_raw_handle: str | None = None
    current_state: CanonicalAgentState | None = None
    stop_requested: bool = False
    stop_disposition: str | None = None
    stop_reason: str | None = None
    finalization_phase: SopPhase | None = None
    envelope_builder: RuntimeEnvelopeBuilder | None = None
    input_tokens_used: int = 0
    output_tokens_used: int = 0
    current_model_invocation_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class RawFragment:
    handle: str
    activation_id: UUID
    receipt_id: UUID
    content_json_string: str
    content_sha256: str
    field_digests: Mapping[str, str]


class EphemeralRawCache:
    def __init__(self) -> None:
        self._fragments: dict[str, RawFragment] = {}
        self._lock = RLock()

    def put(
        self,
        *,
        activation_id: UUID,
        receipt_id: UUID,
        content_json_string: str,
        field_digests: Mapping[str, str],
    ) -> RawFragment:
        fragment = RawFragment(
            handle=f"raw-{new_uuid7()}",
            activation_id=activation_id,
            receipt_id=receipt_id,
            content_json_string=content_json_string,
            content_sha256=canonical_digest(content_json_string),
            field_digests=dict(field_digests),
        )
        with self._lock:
            self._fragments[fragment.handle] = fragment
        return fragment

    def consume(self, handle: str, activation_id: UUID) -> RawFragment:
        with self._lock:
            fragment = self._fragments.pop(handle)
        if fragment.activation_id != activation_id:
            raise PermissionError("raw fragment belongs to another activation")
        return fragment

    def purge_activation(self, activation_id: UUID) -> None:
        with self._lock:
            self._fragments = {
                handle: fragment
                for handle, fragment in self._fragments.items()
                if fragment.activation_id != activation_id
            }


@dataclass(frozen=True, slots=True)
class ModelInvocationAudit:
    invocation_id: UUID
    case_id: UUID
    activation_id: UUID
    phase: SopPhase
    state_version: int
    model_provider: str
    model_id: str
    prompt_bundle_version: str
    prompt_digest: str
    input_digest: str
    output_digest: str
    input_tokens: int
    output_tokens: int
    latency_ms: int


class ModelAuditSink:
    def __init__(self, writer: Callable[[Mapping[str, Any]], None] | None = None) -> None:
        self._records: list[ModelInvocationAudit] = []
        self._lock = RLock()
        self._writer = writer

    def append(self, record: ModelInvocationAudit) -> None:
        with self._lock:
            self._records.append(record)
        if self._writer is not None:
            self._writer(
                {
                    "invocation_id": record.invocation_id,
                    "case_id": record.case_id,
                    "activation_id": record.activation_id,
                    "phase": record.phase.value,
                    "state_version": record.state_version,
                    "model_provider": record.model_provider,
                    "model_id": record.model_id,
                    "prompt_bundle_version": record.prompt_bundle_version,
                    "prompt_digest": record.prompt_digest,
                    "input_digest": record.input_digest,
                    "output_digest": record.output_digest,
                    "input_tokens": record.input_tokens,
                    "output_tokens": record.output_tokens,
                    "latency_ms": record.latency_ms,
                }
            )

    def records(self) -> tuple[ModelInvocationAudit, ...]:
        with self._lock:
            return tuple(self._records)


def sanitized_checkpoint_summary(value: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {
        "objective",
        "selected_frontier_refs",
        "pending_semantic_action",
        "canonical_refs",
    }
    summary = {key: value[key] for key in allowed if key in value}
    serialized = str(summary).lower()
    forbidden = ("content_json_string", "internal_object_locator", "wrapped_dek", "password")
    if any(item in serialized for item in forbidden):
        raise ValueError("working summary contains prohibited raw or credential material")
    return summary
