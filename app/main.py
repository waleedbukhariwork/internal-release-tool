"""The fake 'product' each customer runs inside their silo.

Endpoints:
  GET  /healthz   liveness:  "is the process alive?"
  GET  /readyz    readiness: "can I serve traffic?" (checks the database)
  GET  /version   which version is running + which tenant this is
  GET  /orders    list orders
  POST /orders    create an order  (used by smoke tests later)
"""
import os

import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

APP_VERSION = os.environ.get("APP_VERSION", "dev")
TENANT = os.environ.get("TENANT", "unknown")
REGION = os.environ.get("TENANT_REGION", "us")

# New in v3: tax on orders, per customer region.
# v3.1 fix: v3 forgot 'eu', so EU customers got HTTP 500 on every order.
TAX_RATES = {"us": 0.07, "uk": 0.20, "eu": 0.21}
DATABASE_URL = os.environ["DATABASE_URL"]

app = FastAPI(title="silo-app")


def db():
    return psycopg.connect(DATABASE_URL, connect_timeout=3)


class OrderIn(BaseModel):
    item: str


@app.get("/healthz")
def healthz():
    return {"status": "alive"}


@app.get("/readyz")
def readyz():
    # Ready only if the database answers AND the orders table exists
    # (i.e. migrations have run). Kubernetes won't send traffic until this passes.
    try:
        with db() as conn:
            conn.execute("SELECT 1 FROM orders LIMIT 1")
    except Exception as e:
        raise HTTPException(503, f"not ready: {type(e).__name__}")
    return {"status": "ready"}


@app.get("/version")
def version():
    return {"version": APP_VERSION, "tenant": TENANT, "region": REGION}


@app.get("/orders")
def list_orders():
    with db() as conn:
        # v4 (expand phase): read the new column, fall back to the old one for rows
        # written by an older app version (e.g. during a rollback).
        # v5 (migrate phase): product_name only; migration 003 backfilled old rows.
        # Nothing in v5 reads `item`, so it can be dropped once every silo runs v5+.
        rows = conn.execute("SELECT id, product_name FROM orders ORDER BY id").fetchall()
    return [{"id": r[0], "item": r[1], "product_name": r[1]} for r in rows]


@app.get("/orders/count")
def count_orders():
    # New in v2: a small feature so we have something for smoke tests to verify.
    with db() as conn:
        n = conn.execute("SELECT count(*) FROM orders").fetchone()[0]
    return {"count": n}


@app.post("/orders", status_code=201)
def create_order(order: OrderIn):
    tax_rate = TAX_RATES[REGION]          # KeyError for 'eu' -> HTTP 500
    with db() as conn:
        row = conn.execute(
            # v5: write only the new column (item is nullable since migration 002).
            "INSERT INTO orders (product_name) VALUES (%s) RETURNING id", (order.item,),
        ).fetchone()
    return {"id": row[0], "item": order.item, "tax_rate": tax_rate}
