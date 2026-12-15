"""Transactional forward-only SQL migration runner for V4 PostgreSQL storage (#143)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def _connect(conn_or_dsn: Any):
    if isinstance(conn_or_dsn, str):
        import psycopg

        return psycopg.connect(conn_or_dsn), True
    return conn_or_dsn, False


def discover_migrations(migrations_dir: Path = MIGRATIONS_DIR) -> list[tuple[str, str, str]]:
    files = sorted(migrations_dir.glob("*.sql"))
    out: list[tuple[str, str, str]] = []
    for path in files:
        sql = path.read_text(encoding="utf-8")
        digest = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        out.append((path.stem, sql, digest))
    return out


def apply_migrations(
    conn_or_dsn: Any,
    *,
    migrations_dir: Path = MIGRATIONS_DIR,
) -> list[str]:
    """Apply pending SQL migrations transactionally; rollback completely if any statement fails."""
    conn, owns_conn = _connect(conn_or_dsn)
    applied_now: list[str] = []
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS obs_schema_migrations (
                  version TEXT PRIMARY KEY,
                  checksum TEXT NOT NULL,
                  applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
        conn.commit()

        existing = list_applied_migrations(conn)
        if owns_conn:
            conn.commit()
        for version, sql, digest in discover_migrations(migrations_dir):
            if version in existing:
                if existing[version] != digest:
                    raise RuntimeError(
                        f"Checksum drift detected for already-applied migration {version}: "
                        f"db={existing[version]} vs file={digest}"
                    )
                continue
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(sql)
                    cur.execute(
                        "INSERT INTO obs_schema_migrations (version, checksum) VALUES (%s, %s)",
                        (version, digest),
                    )
            applied_now.append(version)
        return applied_now
    finally:
        if owns_conn:
            conn.close()


def list_applied_migrations(conn_or_dsn: Any) -> dict[str, str]:
    conn, owns_conn = _connect(conn_or_dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT to_regclass('public.obs_schema_migrations') IS NOT NULL
                """
            )
            exists = bool(cur.fetchone()[0])
            if not exists:
                return {}
            cur.execute("SELECT version, checksum FROM obs_schema_migrations ORDER BY version ASC")
            return {row[0]: row[1] for row in cur.fetchall()}
    finally:
        if owns_conn:
            conn.close()


def rollback_check(conn_or_dsn: Any) -> dict[str, Any]:
    """Verify backward-compatible additive schema invariants needed for safe application rollback."""
    conn, owns_conn = _connect(conn_or_dsn)
    try:
        applied = list_applied_migrations(conn)
        required_tables = [
            "obs_schema_migrations",
            "obs_series",
            "obs_revisions",
            "obs_checkpoints",
            "obs_locks",
            "obs_summary_invalidation",
            "obs_health_events",
            "obs_summaries",
            "obs_source_policies",
        ]
        present = {}
        with conn.cursor() as cur:
            for tbl in required_tables:
                cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{tbl}",))
                present[tbl] = bool(cur.fetchone()[0])
        return {
            "compatible_for_app_rollback": all(present.values()),
            "applied_migrations": sorted(applied.keys()),
            "tables_present": present,
        }
    finally:
        if owns_conn:
            conn.close()
