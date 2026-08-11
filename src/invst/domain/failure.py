"""Typed failures used for deterministic routing."""

from dataclasses import dataclass

from invst.contracts.enums import ErrorScope


@dataclass(slots=True)
class DomainFailure(Exception):
    scope: ErrorScope
    code: str
    safe_message: str
    retryable: bool = False

    def __str__(self) -> str:
        return f"{self.scope.value}/{self.code}: {self.safe_message}"
