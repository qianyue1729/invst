# pyright: reportCallIssue=false
# pyright: reportArgumentType=false
"""Apply immutable SQL migrations with digest verification."""

from pathlib import Path

import psycopg

from invst.application.ids import canonical_digest

PROJECT_ROOT = Path(__file__).resolve().parents[4]
MIGRATION_ROOT = PROJECT_ROOT / "migrations"


def apply_migrations(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as connection:
        for path in sorted(MIGRATION_ROOT.glob("*.sql")):
            sql = path.read_text(encoding="utf-8")
            digest = canonical_digest(sql)
            with connection.cursor() as cursor:
                cursor.execute(sql)
                cursor.execute(
                    """
                    INSERT INTO invst_core.schema_migration(version, digest)
                    VALUES (%s, %s)
                    ON CONFLICT (version) DO UPDATE
                    SET digest = EXCLUDED.digest
                    WHERE invst_core.schema_migration.digest = EXCLUDED.digest
                    RETURNING version
                    """,
                    (path.stem, digest),
                )
                if cursor.fetchone() is None:
                    raise RuntimeError(f"migration digest changed after application: {path.name}")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("dsn")
    args = parser.parse_args()
    apply_migrations(args.dsn)
