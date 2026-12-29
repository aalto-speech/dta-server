"""In-place migration from the v1.5.0 schema (unchanged in v1.6.0) to v1.7.0.

WHAT IT DOES

  user_tokens    new table for each user's access token, stored as a hash. Erased with the
                 user by the cascade.

WHY

  The app applies app/schema.sql only when the database file does not exist, so an
  existing database never gets `user_tokens`, and every POST /onboarding fails with
  `no such table`. No existing table or row is touched: existing users have no token until
  their app asks for one.

Run with the stack STOPPED. Idempotent: the table is created only if it is missing, so a
second invocation is a no-op and a failed run can simply be repeated.

    python3 scripts/dta_production/migrate_v1_7_0.py --db /path/to/dta.db          # dry run
    python3 scripts/dta_production/migrate_v1_7_0.py --db /path/to/dta.db --apply
"""
import argparse
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

TABLES = ("users", "assessments", "feedback", "user_cefr_history", "user_requests",
          "user_events")

# A copy of the matching block in app/schema.sql, without the comments, and without
# IF NOT EXISTS because _missing() decides what runs. tests/test_migration_v1_7_0.py
# polices the duplication.
OBJECTS = (
    ("table", "user_tokens", """
        CREATE TABLE user_tokens (
          guid TEXT PRIMARY KEY,
          token_hash TEXT NOT NULL,
          confirmed_at TEXT,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (guid) REFERENCES users (guid) ON DELETE CASCADE
        )
    """),
)


def _exists(db: sqlite3.Connection, kind: str, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type = ? AND name = ?",
                      (kind, name)).fetchone() is not None


def _missing(db: sqlite3.Connection) -> list[tuple[str, str, str]]:
    return [obj for obj in OBJECTS if not _exists(db, obj[0], obj[1])]


def _count(db: sqlite3.Connection, table: str) -> int:
    return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def plan(db: sqlite3.Connection) -> list[str]:
    """What this run would change, in the order it would happen."""

    return [f"CREATE {kind.upper()} {name}" for kind, name, _ in _missing(db)]


def migrate(db: sqlite3.Connection) -> None:
    """Apply every outstanding step in one transaction. Safe to run twice."""

    missing = _missing(db)
    if not missing:
        return

    # pysqlite does not open a transaction before DDL on its own, so without this
    # each CREATE would commit separately and a failure could leave half a migration.
    db.execute("BEGIN")
    try:
        for _, _, ddl in missing:
            db.execute(ddl)
    except Exception:
        db.rollback()
        raise
    db.commit()


def verify(db: sqlite3.Connection, before: dict[str, int]) -> list[str]:
    """Post-conditions. Returns a list of problems; empty means the migration held."""

    problems = [f"{kind} {name} is missing" for kind, name, _ in _missing(db)]
    if problems:
        return problems

    columns = {row[1] for row in db.execute("PRAGMA table_info(user_tokens)")}
    if columns != {"guid", "token_hash", "confirmed_at", "created_at"}:
        problems.append(f"user_tokens has the wrong columns: {sorted(columns)}")

    # Without the cascade, a deleted user's token would stay behind.
    cascades = [(row[2], row[6]) for row in db.execute(
        "PRAGMA foreign_key_list(user_tokens)")]
    if cascades != [("users", "CASCADE")]:
        problems.append(f"user_tokens foreign keys are wrong: {cascades}")

    # Existing data must be untouched.
    for table in TABLES:
        after = _count(db, table)
        if after != before[table]:
            problems.append(f"{table}: {before[table]} row(s) before, {after} after")

    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        problems.append("integrity_check failed")

    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path, help="path to dta.db")
    parser.add_argument("--apply", action="store_true",
                        help="write the changes (otherwise this is a dry run)")
    parser.add_argument("--no-backup", action="store_true",
                        help="skip the pre-migration copy (not recommended)")
    args = parser.parse_args()

    if not args.db.is_file():
        print(f"no such database: {args.db}", file=sys.stderr)
        return 2

    with sqlite3.connect(args.db) as db:
        db.execute("PRAGMA foreign_keys = ON")
        steps = plan(db)
        before = {table: _count(db, table) for table in TABLES}

    print("before: " + ", ".join(f"{k}={v}" for k, v in before.items()))

    if not steps:
        print("nothing to do: the database is already on the v1.7.0 schema")
        return 0

    print("\nplanned:")
    for step in steps:
        print(f"  - {step}")

    if not args.apply:
        print("\ndry run. re-run with --apply to write these changes.")
        return 0

    if not args.no_backup:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = args.db.with_name(f"{args.db.name}.pre-v1.7.0.{stamp}")
        # sqlite3's own backup API rather than a file copy: it is consistent even if
        # something is mid-write, and it does not need the WAL to be checkpointed first.
        with sqlite3.connect(args.db) as src, sqlite3.connect(backup) as dst:
            src.backup(dst)
        print(f"\nbackup: {backup}")

    with sqlite3.connect(args.db) as db:
        db.execute("PRAGMA foreign_keys = ON")
        migrate(db)

    with sqlite3.connect(args.db) as db:
        db.execute("PRAGMA foreign_keys = ON")
        problems = verify(db, before)
        after = {table: _count(db, table) for table in TABLES}

    print("after:  " + ", ".join(f"{k}={v}" for k, v in after.items()))

    if problems:
        print("\nFAILED:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    print("\nmigration complete and verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
