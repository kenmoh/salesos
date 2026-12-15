"""Focused checks for accounting database migrations."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace


def test_journal_overload_migration_drops_store_only_signature():
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "e4f6a8c0d2b1_drop_stale_post_journal_overload.py"
    )
    spec = importlib.util.spec_from_file_location(
        "drop_stale_post_journal_overload", migration_path
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    statements = []
    migration.op = SimpleNamespace(execute=statements.append)
    migration.upgrade()

    assert statements == [
        "DROP FUNCTION IF EXISTS "
        "fn_post_journal(uuid,uuid,text,jsonb,uuid,varchar,uuid)"
    ]