"""Connections and database creation.

Two SQLite files are produced by the generator:

- ``plant.db`` -- the plant model the agent will query (``schema.PLANT_SCHEMA``);
- ``plant_ground_truth.db`` -- the injected faults and notification labels
  (``schema.GROUND_TRUTH_SCHEMA``), used only by evaluation.

The separation is an **interface boundary, not a security boundary**. Nothing in the plant
database (no table, view, trigger, column or ``ATTACH``) refers to the ground-truth file, so a tool
that is given only the plant file cannot reach a label through SQL. Anyone with file-system access
can still open the ground-truth file; no file permission is set or relied on. Keeping the agent away
from it is a matter of which path the agent's tools are configured with.
"""

from __future__ import annotations

from pathlib import Path
import sqlite3

from shopfloor.schema import GROUND_TRUTH_SCHEMA, PLANT_SCHEMA

PLANT_FILENAME = "plant.db"
GROUND_TRUTH_FILENAME = "plant_ground_truth.db"


def connect(path: str | Path) -> sqlite3.Connection:
    """Open a SQLite connection with foreign-key enforcement switched on.

    SQLite leaves foreign keys off by default and the setting is per connection, so every connection
    in this project must come from here.
    """
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA foreign_keys = ON")
    if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:  # pragma: no cover - defensive
        conn.close()
        raise RuntimeError("SQLite build does not support foreign-key enforcement")
    return conn


def create_plant_db(path: str | Path) -> sqlite3.Connection:
    conn = connect(path)
    conn.executescript(PLANT_SCHEMA)
    return conn


def create_ground_truth_db(path: str | Path) -> sqlite3.Connection:
    conn = connect(path)
    conn.executescript(GROUND_TRUTH_SCHEMA)
    return conn
