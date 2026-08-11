"""Fail-closed allowlist for the only supported automatic external effect."""

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class AutoEscalationGate:
    enabled: bool
    allowed_asset_version_ids: frozenset[UUID]

    def allows(
        self,
        *,
        asset_mode: str,
        asset_bundle_version_id: UUID | None,
        asset_status: str,
        proof_valid: bool,
    ) -> bool:
        return (
            self.enabled
            and proof_valid
            and asset_mode == "APPROVED"
            and asset_status == "APPROVED"
            and asset_bundle_version_id is not None
            and asset_bundle_version_id in self.allowed_asset_version_ids
        )
