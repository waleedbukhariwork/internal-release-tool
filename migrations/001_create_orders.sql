-- Migration 001: first table for the product.
-- Applied once per silo; tracked in schema_migrations so re-runs are skipped.
CREATE TABLE IF NOT EXISTS orders (
    id    SERIAL PRIMARY KEY,
    item  TEXT NOT NULL
);
