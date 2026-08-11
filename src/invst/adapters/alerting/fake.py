"""Idempotent dry-run alert escalation adapter for the T-002 slice."""

from threading import RLock

from invst.application.ids import canonical_digest


class FakeAlertEscalationAdapter:
    def __init__(self) -> None:
        self._effects: dict[str, str] = {}
        self._lock = RLock()

    @property
    def escalation_count(self) -> int:
        with self._lock:
            return len(self._effects)

    def escalate_alert(self, *, alert_external_ref: str, idempotency_key: str) -> str:
        with self._lock:
            provider_ref = self._effects.get(idempotency_key)
            if provider_ref is None:
                provider_ref = (
                    f"dry-run:{canonical_digest([alert_external_ref, idempotency_key])[:16]}"
                )
                self._effects[idempotency_key] = provider_ref
            return provider_ref
