"""Shared deterministic system fixture."""

import pytest

from invst.testing.system import TestSystem, create_test_system


@pytest.fixture
def system() -> TestSystem:
    return create_test_system()
