-- Migration 002 (EXPAND): start renaming orders.item -> orders.product_name.
-- Additive only, so the PREVIOUS app version (v3.1) keeps working. Rollback stays safe.
--   1. add the new column
--   2. relax NOT NULL on the old column (a later version will stop writing it)
--   3. backfill existing rows
-- (Large tables: backfill in batches to avoid long locks.)
ALTER TABLE orders ADD COLUMN IF NOT EXISTS product_name TEXT;
ALTER TABLE orders ALTER COLUMN item DROP NOT NULL;
UPDATE orders SET product_name = item WHERE product_name IS NULL;
