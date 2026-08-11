"""Fail when runtime code or exported API contracts expose alert-closing authority."""

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCANNED_ROOTS = (PROJECT_ROOT / "src" / "invst", PROJECT_ROOT / "schemas" / "contracts")
SELF = Path(__file__).resolve()
FORBIDDEN = re.compile(r"\b(?:close_alert|alert_close|auto_close_alert)\b", re.IGNORECASE)


def violations() -> list[str]:
    found: list[str] = []
    for root in SCANNED_ROOTS:
        for path in root.rglob("*"):
            if not path.is_file() or path.resolve() == SELF or path.suffix not in {".py", ".json"}:
                continue
            content = path.read_text(encoding="utf-8")
            if FORBIDDEN.search(content):
                found.append(str(path.relative_to(PROJECT_ROOT)))
    return found


def main() -> int:
    found = violations()
    if found:
        raise SystemExit("forbidden alert-closing capability found in: " + ", ".join(found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
