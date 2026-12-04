"""Simulated ERP order service and the signed approval grants that gate it.

- :mod:`shopfloor.erp.store` keeps orders and spent grant nonces in the ERP's own SQLite file;
- :mod:`shopfloor.erp.service` is the orders API (``POST /orders``, ``GET /orders/{id}``);
- :mod:`shopfloor.erp.grants` signs and verifies grants and serves ``POST /grants`` as a
  separate application on its own port, which the agent's MCP server is never configured with.
"""
