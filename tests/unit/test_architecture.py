"""Import-boundary checks that do not require optional infrastructure packages."""

import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DOMAIN_ROOT = PROJECT_ROOT / "src" / "invst" / "domain"
FORBIDDEN_PREFIXES = (
    "invst.adapters",
    "invst.app",
    "invst.workers",
    "deepagents",
    "langgraph",
    "psycopg",
    "neo4j",
    "boto3",
)


def imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_domain_has_no_infrastructure_dependencies() -> None:
    violations: list[str] = []
    for source in DOMAIN_ROOT.rglob("*.py"):
        for module in imported_modules(source):
            if module.startswith(FORBIDDEN_PREFIXES):
                violations.append(f"{source.relative_to(PROJECT_ROOT)} imports {module}")
    assert violations == []
