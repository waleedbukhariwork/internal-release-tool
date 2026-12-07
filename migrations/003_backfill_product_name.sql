-- Migration 003 (still EXPAND-safe): backfill rows written by an older app version
-- (e.g. v3.1 during the Phase 6 rollback) so v5 can read product_name alone.
-- Idempotent: only touches rows that are still missing a value.
UPDATE orders SET product_name = item WHERE product_name IS NULL;
