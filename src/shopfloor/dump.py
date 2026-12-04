"""Canonical, order-independent dump of a SQLite database, and its SHA-256 digest.

Raw file bytes are not comparable between runs (page layout, free lists, SQLite version), so
determinism is judged on content: the schema objects' SQL, then every row of every table, each
row serialised as JSON and the rows of a table sorted. Two databases with the same digest hold
the same schema and the same rows.
"""

from __future__ import annotations

from collections.abc import Iterator
import hashlib
import json
from pathlib import Path
import sqlite3


def canonical_lines(path: str | Path) -> Iterator[str]:
    conn = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        objects = conn.execute(
            "SELECT type, name, coalesce(sql, '') FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        for obj_type, name, sql in objects:
            yield f"#schema {obj_type} {name} {sql}"
        for (table,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ):
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            yield f"#table {table} {json.dumps(cols)}"
            rows = [
                json.dumps(list(r), ensure_ascii=False, separators=(",", ":"))
                for r in conn.execute(f"SELECT * FROM {table}")
            ]
            rows.sort()
            yield from rows
    finally:
        conn.close()


def digest(path: str | Path) -> str:
    h = hashlib.sha256()
    for line in canonical_lines(path):
        h.update(line.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def dataset_digest(plant_path: str | Path, gt_path: str | Path) -> dict[str, str]:
    plant = digest(plant_path)
    gt = digest(gt_path)
    combined = hashlib.sha256(f"{plant}\n{gt}\n".encode()).hexdigest()
    return {"plant": plant, "ground_truth": gt, "dataset": combined}
