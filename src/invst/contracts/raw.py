"""Raw-evidence read and lifecycle boundary contracts."""

from typing import Literal
from uuid import UUID

from pydantic import Field

from invst.contracts.base import BoundedStr, ContractModel, NonEmptyStr, Sha256


class RawReadPrincipal(ContractModel):
    contract_version: Literal["raw-read-principal.v1"] = "raw-read-principal.v1"
    actor_id: NonEmptyStr
    deployment_id: UUID
    roles: list[Literal["RAW_EVIDENCE_READER", "ASSET_APPROVER", "RETENTION_ADMIN"]] = Field(
        min_length=1, max_length=3
    )


class RawFragmentRequest(ContractModel):
    contract_version: Literal["raw-fragment-request.v1"] = "raw-fragment-request.v1"
    case_id: UUID
    receipt_id: UUID
    record_selectors: list[NonEmptyStr] = Field(min_length=1, max_length=20)
    field_paths: list[NonEmptyStr] = Field(min_length=1, max_length=100)
    purpose: Literal["NORMALIZE_EVENT", "RESOLVE_FIELD_AMBIGUITY", "HUMAN_REVIEW"]


class RawFragmentHandle(ContractModel):
    contract_version: Literal["raw-fragment-handle.v1"] = "raw-fragment-handle.v1"
    fragment_handle: NonEmptyStr
    receipt_id: UUID
    content_sha256: Sha256
    field_digests: dict[str, Sha256]
    record_count: int = Field(ge=0)
    truncated: bool


class SetRetentionHoldRequest(ContractModel):
    raw_object_id: UUID
    actor_id: NonEmptyStr
    reason: BoundedStr
    effect_key: NonEmptyStr
