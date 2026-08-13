"""An isolated PostgreSQL database for evaluation persistence tests."""

import os
from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo


@pytest.fixture
def evaluation_postgres_dsn() -> Iterator[str]:
    base_dsn = os.getenv("INVST_TEST_POSTGRES_DSN", "").strip()
    if not base_dsn:
        pytest.skip("INVST_TEST_POSTGRES_DSN is not configured")

    database_name = f"invst_eval_{uuid4().hex}"
    parameters = conninfo_to_dict(base_dsn)
    admin_parameters = {**parameters, "dbname": "postgres"}
    try:
        with psycopg.connect(make_conninfo(**admin_parameters), autocommit=True) as connection:
            connection.execute(
                sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name))
            )
    except psycopg.Error as error:
        pytest.skip(f"cannot create isolated PostgreSQL test database: {error}")

    test_dsn = make_conninfo(**{**parameters, "dbname": database_name})
    try:
        yield test_dsn
    finally:
        with psycopg.connect(make_conninfo(**admin_parameters), autocommit=True) as connection:
            connection.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (database_name,),
            )
            connection.execute(
                sql.SQL("DROP DATABASE {}").format(sql.Identifier(database_name))
            )
