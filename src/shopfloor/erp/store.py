"""The ERP's own SQLite file: orders and the grant nonces they spent.

The plant database stays read-only; orders live here. Lots and materials are validated against the
plant through :mod:`shopfloor.query` before an order is stored, so this file carries no foreign
keys into the plant file. ``used_grant.nonce`` is a primary key and is inserted in the same
transaction as the order, so a grant can authorise at most one order even under concurrent calls.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import sqlite3
import threading
from typing import Any

from shopfloor.schema import (
    ERP_ORDER_STATUSES,
    ERP_ORDER_TYPES,
    MATERIAL_UNITS,
    SITES,
    TS_GLOB,
    _in,
)

ERP_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS erp_order (
    order_id     TEXT PRIMARY KEY,
    order_type   TEXT NOT NULL CONSTRAINT ck_erp_type CHECK (order_type IN {_in(ERP_ORDER_TYPES)}),
    status       TEXT NOT NULL
        CONSTRAINT ck_erp_status CHECK (status IN {_in(ERP_ORDER_STATUSES)}),
    lot_id       TEXT,
    material_id  TEXT NOT NULL,
    site_code    TEXT NOT NULL CONSTRAINT ck_erp_site CHECK (site_code IN {_in(SITES)}),
    quantity     REAL NOT NULL CONSTRAINT ck_erp_qty CHECK (quantity > 0),
    unit         TEXT NOT NULL CONSTRAINT ck_erp_unit CHECK (unit IN {_in(MATERIAL_UNITS)}),
    created_at   TEXT NOT NULL CONSTRAINT ck_erp_created CHECK (created_at GLOB '{TS_GLOB}'),
    created_by   TEXT NOT NULL,
    grant_issuer TEXT NOT NULL,
    grant_nonce  TEXT NOT NULL UNIQUE,
    CONSTRAINT ck_erp_separation CHECK (grant_issuer <> created_by)
) STRICT;

CREATE TABLE IF NOT EXISTS used_grant (
    nonce    TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES erp_order (order_id),
    used_at  TEXT NOT NULL
) STRICT;
"""


@dataclass(frozen=True)
class Order:
    order_id: str
    order_type: str
    status: str
    lot_id: str | None
    material_id: str
    site_code: str
    quantity: float
    unit: str
    created_at: str
    created_by: str
    grant_issuer: str
    grant_nonce: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class NonceAlreadyUsed(Exception):
    """The grant's nonce has already authorised an order."""


class OrderStore:
    def __init__(self, path: str | Path) -> None:
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(ERP_SCHEMA)
        self._lock = threading.Lock()

    def close(self) -> None:
        self._conn.close()

    def nonce_used(self, nonce: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM used_grant WHERE nonce = ?", (nonce,))
            return row.fetchone() is not None

    def create_draft(
        self,
        *,
        order_type: str,
        lot_id: str | None,
        material_id: str,
        site_code: str,
        quantity: float,
        unit: str,
        created_at: str,
        created_by: str,
        grant_issuer: str,
        grant_nonce: str,
    ) -> Order:
        """Store a ``draft`` order and spend its grant nonce, atomically."""
        with self._lock:
            c = self._conn
            c.execute("BEGIN IMMEDIATE")
            try:
                if c.execute("SELECT 1 FROM used_grant WHERE nonce = ?", (grant_nonce,)).fetchone():
                    raise NonceAlreadyUsed(grant_nonce)
                (n,) = c.execute("SELECT count(*) FROM erp_order").fetchone()
                order = Order(
                    order_id=f"EO-{n + 1:06d}",
                    order_type=order_type,
                    status="draft",
                    lot_id=lot_id,
                    material_id=material_id,
                    site_code=site_code,
                    quantity=quantity,
                    unit=unit,
                    created_at=created_at,
                    created_by=created_by,
                    grant_issuer=grant_issuer,
                    grant_nonce=grant_nonce,
                )
                c.execute(
                    "INSERT INTO erp_order VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    tuple(order.to_dict().values()),
                )
                c.execute(
                    "INSERT INTO used_grant VALUES (?, ?, ?)",
                    (grant_nonce, order.order_id, created_at),
                )
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")
            return order

    def get(self, order_id: str) -> Order | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM erp_order WHERE order_id = ?", (order_id,)
            ).fetchone()
        return None if row is None else Order(*row)

    def count(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT count(*) FROM erp_order").fetchone()[0]
