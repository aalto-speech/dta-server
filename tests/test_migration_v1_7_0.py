# pylint: disable=redefined-outer-name

"""The v1.5.0 -> v1.7.0 in-place migration must land on exactly the v1.7.0 schema.

tests/fixtures/schema_v1_5_0.sql is the released v1.5.0 schema, captured from the tag. v1.6.0
did not change it.
"""

import importlib.util
import re
import sqlite3
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "dta_production" / "migrate_v1_7_0.py"
SCHEMA_V1_7_0 = REPO / "app" / "schema.sql"
SCHEMA_V1_5_0 = Path(__file__).parent / "fixtures" / "schema_v1_5_0.sql"
GUID = "7f0c2f0e-6a63-4c0e-9d0f-0d6a3a4f2b11"


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("migrate_v1_7_0", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build(path: Path, schema: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.executescript(schema.read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys = ON")
    db.execute(
        "INSERT INTO users (guid, consent_accepted, consent_timestamp, cefr_level) "
        "VALUES (?, 1, '2026-01-01T00:00:00Z', 'A2')", (GUID,))
    db.commit()
    return db


def _schema(db: sqlite3.Connection) -> dict[tuple[str, str], str]:
    """Every table, view and index with its DDL, without comments or IF NOT EXISTS."""

    def _normalise(sql: str) -> str:
        sql = re.sub(r"\s+", " ", re.sub(r"--[^\n]*", "", sql)).strip()
        return sql.replace("IF NOT EXISTS ", "")

    return {
        (kind, name): _normalise(sql)
        for kind, name, sql in db.execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'")
    }


def test_migrated_schema_matches_a_fresh_one(migration, tmp_path):
    old = _build(tmp_path / "old.db", SCHEMA_V1_5_0)
    migration.migrate(old)

    assert _schema(old) == _schema(_build(tmp_path / "new.db", SCHEMA_V1_7_0))


def test_migration_is_idempotent_and_keeps_tokens(migration, tmp_path):
    db = _build(tmp_path / "old.db", SCHEMA_V1_5_0)
    migration.migrate(db)
    db.execute("INSERT INTO user_tokens (guid, token_hash) VALUES (?, 'hash')", (GUID,))
    db.commit()

    assert migration.plan(db) == []
    migration.migrate(db)

    assert db.execute("SELECT guid, token_hash FROM user_tokens").fetchall() == [
        (GUID, "hash")]


def test_the_token_goes_with_the_user(migration, tmp_path):
    db = _build(tmp_path / "old.db", SCHEMA_V1_5_0)
    migration.migrate(db)
    db.execute("INSERT INTO user_tokens (guid, token_hash) VALUES (?, 'hash')", (GUID,))
    db.execute("DELETE FROM users WHERE guid = ?", (GUID,))

    assert db.execute("SELECT COUNT(*) FROM user_tokens").fetchone()[0] == 0


def test_cli_dry_run_then_apply(migration, tmp_path, monkeypatch, capsys):
    """The dry run writes nothing; --apply backs up, migrates and verifies."""

    path = tmp_path / "dta.db"
    _build(path, SCHEMA_V1_5_0).close()

    monkeypatch.setattr("sys.argv", ["migrate_v1_7_0.py", "--db", str(path)])
    assert migration.main() == 0
    assert "dry run" in capsys.readouterr().out
    with sqlite3.connect(path) as db:
        assert migration.plan(db) == ["CREATE TABLE user_tokens"]

    monkeypatch.setattr("sys.argv", ["migrate_v1_7_0.py", "--db", str(path), "--apply"])
    assert migration.main() == 0
    assert "migration complete and verified" in capsys.readouterr().out
    assert len(list(tmp_path.glob("dta.db.pre-v1.7.0.*"))) == 1

    assert migration.main() == 0
    assert "nothing to do" in capsys.readouterr().out
