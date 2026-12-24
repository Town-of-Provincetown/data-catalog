"""One-shot CLI for V4 PostgreSQL storage migrations, stats, backups, and restore parity (#143)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .backup import backup_database, restore_database, verify_restore_parity
from .migrator import apply_migrations, rollback_check
from .pg_store import PostgresObservationStore


def bootstrap(dsn: str, read_password: str, write_password: str) -> list[str]:
    """Create or update the least-privilege login roles, then apply migrations. Safe to run again."""
    import psycopg
    from psycopg import sql

    if not dsn or not read_password or not write_password:
        raise SystemExit("bootstrap requires OBS_DB_MIGRATE_URL, OBS_DB_READ_PASSWORD and OBS_DB_WRITE_PASSWORD")
    with psycopg.connect(dsn) as conn:
        for role, password in (("obs_read", read_password), ("obs_write", write_password)):
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            conn.execute(
                sql.SQL("{} ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}").format(
                    sql.SQL("ALTER" if exists else "CREATE"), sql.Identifier(role), sql.Literal(password)
                )
            )
    return apply_migrations(dsn)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Town of Provincetown V4 Observation Storage CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_mig = sub.add_parser("migrate", help="Apply SQL migrations")
    p_mig.add_argument("--dsn", default=os.environ.get("OBS_DB_MIGRATE_URL", ""))

    p_boot = sub.add_parser("bootstrap", help="Create the read and write roles, then apply SQL migrations")
    p_boot.add_argument("--dsn", default=os.environ.get("OBS_DB_MIGRATE_URL", ""))

    p_stats = sub.add_parser("stats", help="Show database counts and rollback status")
    p_stats.add_argument("--dsn", default=os.environ.get("OBS_DB_READ_URL") or os.environ.get("OBS_DB_MIGRATE_URL", ""))

    p_bk = sub.add_parser("backup", help="Run pg_dump backup with SHA-256")
    p_bk.add_argument("--dsn", default=os.environ.get("OBS_DB_MIGRATE_URL", ""))
    p_bk.add_argument("--out", type=Path, required=True)

    p_vr = sub.add_parser("verify-restore", help="Restore backup into target DB and verify parity")
    p_vr.add_argument("--dump", type=Path, required=True)
    p_vr.add_argument("--source-dsn", required=True)
    p_vr.add_argument("--target-dsn", required=True)
    p_vr.add_argument("--station", required=True)
    p_vr.add_argument("--start", required=True)
    p_vr.add_argument("--end", required=True)

    args = parser.parse_args(argv)
    if args.cmd == "migrate":
        applied = apply_migrations(args.dsn)
        chk = rollback_check(args.dsn)
        print(json.dumps({"applied": applied, "check": chk}, indent=2))
        return 0

    if args.cmd == "bootstrap":
        applied = bootstrap(
            args.dsn,
            os.environ.get("OBS_DB_READ_PASSWORD", ""),
            os.environ.get("OBS_DB_WRITE_PASSWORD", ""),
        )
        print(json.dumps({"applied": applied, "check": rollback_check(args.dsn)}, indent=2))
        return 0

    if args.cmd == "stats":
        store = PostgresObservationStore(args.dsn, mode="test")
        chk = rollback_check(args.dsn)
        print(json.dumps({"stats": store.stats(), "check": chk}, indent=2))
        return 0

    if args.cmd == "backup":
        res = backup_database(args.dsn, args.out)
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "verify-restore":
        restore_database(args.dump, args.target_dsn)
        src = PostgresObservationStore(args.source_dsn, mode="test")
        dst = PostgresObservationStore(args.target_dsn, mode="test")
        parity = verify_restore_parity(src, dst, station=args.station, start=args.start, end=args.end)
        print(json.dumps(parity, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
