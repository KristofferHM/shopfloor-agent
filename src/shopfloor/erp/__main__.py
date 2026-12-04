"""Run the ERP stub's two services, each in its own process on its own port.

    SHOPFLOOR_GRANT_KEY=... uv run python -m shopfloor.erp orders --db plant.db --store erp.db
    SHOPFLOOR_GRANT_KEY=... uv run python -m shopfloor.erp grants

``orders`` (default port 8701) is the only one the agent's MCP server is given. ``grants``
(default port 8702) is for human approvers. Both refuse to start without ``SHOPFLOOR_GRANT_KEY``.
"""

from __future__ import annotations

import argparse
import sys

from shopfloor.erp.grants import GrantIssuer, GrantKeyError, GrantVerifier, load_grant_key

ORDERS_PORT = 8701
GRANTS_PORT = 8702


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m shopfloor.erp", description=__doc__)
    sub = parser.add_subparsers(dest="service", required=True)
    orders = sub.add_parser("orders", help="POST /orders, GET /orders/{id}")
    orders.add_argument("--db", required=True, help="plant.db, opened read-only")
    orders.add_argument("--store", required=True, help="the ERP's own SQLite file")
    orders.add_argument("--port", type=int, default=ORDERS_PORT)
    grants = sub.add_parser("grants", help="POST /grants (approvers only)")
    grants.add_argument("--port", type=int, default=GRANTS_PORT)
    args = parser.parse_args(argv)

    try:
        key = load_grant_key()
    except GrantKeyError as e:
        print(f"refusing to start: {e}", file=sys.stderr)
        return 2

    import uvicorn

    if args.service == "orders":
        from shopfloor.erp.service import create_orders_app
        from shopfloor.erp.store import OrderStore
        from shopfloor.query import PlantQuery

        app = create_orders_app(
            PlantQuery.open(args.db), OrderStore(args.store), GrantVerifier(key)
        )
    else:
        from shopfloor.erp.grants import create_grants_app

        app = create_grants_app(GrantIssuer(key))
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
