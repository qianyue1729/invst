"""Checkpoint serialization must fail closed."""

import os

import pytest

from invst.adapters.postgres.checkpoint import strict_checkpoint_serializer


def test_test_runtime_enables_strict_msgpack() -> None:
    assert os.environ["LANGGRAPH_STRICT_MSGPACK"].lower() == "true"


def test_checkpoint_serializer_has_no_pickle_fallback_or_custom_allowlist() -> None:
    serializer = strict_checkpoint_serializer()
    assert serializer.pickle_fallback is False
    assert serializer._allowed_msgpack_modules is None


def test_unsupported_application_object_is_not_pickled() -> None:
    serializer = strict_checkpoint_serializer()
    with pytest.raises(TypeError):
        serializer.dumps_typed(object())
