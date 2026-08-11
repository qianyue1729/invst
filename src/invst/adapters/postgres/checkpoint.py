"""Fail-closed LangGraph PostgreSQL checkpointer construction."""

from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer


def strict_checkpoint_serializer() -> JsonPlusSerializer:
    """Allow LangGraph's built-in safe msgpack types and never fall back to pickle."""

    return JsonPlusSerializer(
        pickle_fallback=False,
        allowed_json_modules=None,
        allowed_msgpack_modules=None,
    )


def create_async_postgres_saver(conn: Any) -> AsyncPostgresSaver:
    """Create a saver whose serializer cannot deserialize arbitrary application types.

    Deployment bootstrap remains responsible for awaiting ``saver.setup()`` once.
    ``conn`` is intentionally typed at the adapter boundary because the upstream saver
    accepts either an async psycopg connection or pool through a private compatibility
    alias.
    """

    return AsyncPostgresSaver(conn=conn, serde=strict_checkpoint_serializer())
