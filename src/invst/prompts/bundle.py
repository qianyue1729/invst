"""Load the canonical prompt text from the approved implementation contract."""

import re
from dataclasses import dataclass
from pathlib import Path

from invst.application.ids import canonical_digest
from invst.contracts.enums import SopPhase

PROJECT_ROOT = Path(__file__).resolve().parents[3]
PROMPT_CONTRACT = PROJECT_ROOT / "specs" / "IMPL-instructions.md"

PHASE_HEADINGS = {
    SopPhase.ADAPTING: "## 5. `capability-adaptation` Phase Contract v1",
    SopPhase.PLANNING: "## 6. `frontier-planning` Phase Contract v1",
    SopPhase.REVIEWING: "## 7. `evidence-review` Phase Contract v1",
    SopPhase.CONCLUDING: "## 8. `case-conclusion` Phase Contract v1",
}


def _first_text_fence(document: str, heading: str) -> str:
    start = document.find(heading)
    if start < 0:
        raise ValueError(f"prompt heading is missing: {heading}")
    next_heading = document.find("\n## ", start + len(heading))
    section = document[start : next_heading if next_heading >= 0 else len(document)]
    match = re.search(r"```text\r?\n(.*?)\r?\n```", section, re.DOTALL)
    if match is None:
        raise ValueError(f"canonical text fence is missing below: {heading}")
    return match.group(1).strip()


@dataclass(frozen=True, slots=True)
class PromptBundle:
    version: str
    core_policy: str
    sop: str
    phase_contracts: dict[SopPhase, str]
    source_digest: str

    @classmethod
    def load(cls, path: Path = PROMPT_CONTRACT) -> "PromptBundle":
        document = path.read_text(encoding="utf-8")
        core = _first_text_fence(document, "## 2. `Agent Core Policy v1`")
        sop = _first_text_fence(document, "## 3. `Alert Tracing SOP v1`")
        phases = {
            phase: _first_text_fence(document, heading) for phase, heading in PHASE_HEADINGS.items()
        }
        return cls(
            version="prompt-bundle.v1",
            core_policy=core,
            sop=sop,
            phase_contracts=phases,
            source_digest=canonical_digest(document),
        )

    def system_prompt(self, phase: SopPhase, runtime_envelope: str) -> str:
        try:
            phase_contract = self.phase_contracts[phase]
        except KeyError as error:
            raise ValueError(f"phase {phase.value} must not invoke the model") from error
        return "\n\n".join(
            (
                self.core_policy,
                self.sop,
                phase_contract,
                "RUNTIME ENVELOPE (trusted host control)\n" + runtime_envelope,
            )
        )
