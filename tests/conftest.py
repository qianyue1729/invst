"""Shared deterministic system fixture and release-test preflight."""

import os

import pytest

from invst.testing.system import TestSystem, create_test_system


def pytest_sessionstart(session: pytest.Session) -> None:
    del session
    require_postgres = os.getenv("INVST_REQUIRE_POSTGRES_TESTS", "").lower() in {
        "1",
        "true",
        "yes",
    }
    if require_postgres and not os.getenv("INVST_TEST_POSTGRES_DSN"):
        pytest.exit(
            "INVST_TEST_POSTGRES_DSN is required for the release verification suite",
            returncode=4,
        )


@pytest.fixture
def system() -> TestSystem:
    return create_test_system()


@pytest.fixture
def postgres_dsn() -> str:
    dsn = os.getenv("INVST_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.fail(
            "PostgreSQL test selected but INVST_TEST_POSTGRES_DSN is not configured",
            pytrace=False,
        )
    return dsn
