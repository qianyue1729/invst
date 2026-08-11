"""Side-effect-free comparison of investigation output with analyst judgment."""

from dataclasses import dataclass
from uuid import UUID

from invst.application.ids import canonical_digest


@dataclass(frozen=True, slots=True)
class ShadowComparison:
    case_id: UUID
    report_result: str
    analyst_result: str
    agrees: bool
    report_digest: str
    external_effect_count: int = 0


class ShadowComparator:
    def compare(
        self,
        *,
        case_id: UUID,
        report: dict[str, object],
        analyst_result: str,
    ) -> ShadowComparison:
        result = str(report["result"])
        return ShadowComparison(
            case_id=case_id,
            report_result=result,
            analyst_result=analyst_result,
            agrees=result == analyst_result,
            report_digest=canonical_digest(report),
        )
