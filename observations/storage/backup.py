"""PostgreSQL backup, isolated restore, and parity verification helpers (#143)."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

from .pg_store import PostgresObservationStore


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            h.update(chunk)
    return h.hexdigest()


def backup_database(source_dsn: str, dump_path: Path) -> dict[str, Any]:
    """Create a custom-format PostgreSQL backup + SHA-256 checksum outside Git."""
    dump_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "pg_dump",
            "--format=custom",
            "--no-owner",
            "--no-acl",
            "--file",
            str(dump_path),
            source_dsn,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pg_dump failed: {proc.stderr.strip()}")
    digest = sha256_file(dump_path)
    sha_path = Path(f"{dump_path}.sha256")
    sha_path.write_text(f"{digest}  {dump_path.name}\n", encoding="utf-8")
    return {
        "dump_path": str(dump_path),
        "sha256": digest,
        "bytes": dump_path.stat().st_size,
    }


def restore_database(dump_path: Path, target_dsn: str, *, expected_sha256: str | None = None) -> None:
    """Verify backup checksum and restore into a separate isolated target database."""
    if expected_sha256 is not None:
        actual = sha256_file(dump_path)
        if actual != expected_sha256:
            raise RuntimeError(f"Backup checksum mismatch: expected {expected_sha256}, got {actual}")
    proc = subprocess.run(
        [
            "pg_restore",
            "--clean",
            "--if-exists",
            "--no-owner",
            "--no-acl",
            "--dbname",
            target_dsn,
            str(dump_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pg_restore failed: {proc.stderr.strip()}")


def verify_restore_parity(
    source_store: PostgresObservationStore,
    restored_store: PostgresObservationStore,
    *,
    station: str,
    start: str,
    end: str,
    kind: str | None = None,
) -> dict[str, Any]:
    """Compare stats, range row counts, coverage, and sampled values between primary and restored DBs."""
    src_stats = source_store.stats()
    dst_stats = restored_store.stats()
    if src_stats != dst_stats:
        raise AssertionError(f"Restored stats mismatch: source={src_stats} vs restored={dst_stats}")

    src_range = source_store.range(station=station, start=start, end=end, kind=kind, limit=5000)
    dst_range = restored_store.range(station=station, start=start, end=end, kind=kind, limit=5000)
    if len(src_range["rows"]) != len(dst_range["rows"]):
        raise AssertionError(
            f"Restored range count mismatch: {len(src_range['rows'])} vs {len(dst_range['rows'])}"
        )
    if src_range["coverage"] != dst_range["coverage"]:
        raise AssertionError(
            f"Restored coverage mismatch: {src_range['coverage']} vs {dst_range['coverage']}"
        )
    if src_range["rows"] != dst_range["rows"]:
        raise AssertionError("Restored sample row values mismatch primary store")
    return {
        "parity_ok": True,
        "stats": dst_stats,
        "sample_rows": len(dst_range["rows"]),
        "coverage": dst_range["coverage"],
    }
