-- Migration 004 (CONTRACT): finish renaming orders.item -> orders.product_name.
-- Only safe once NO running app version reads or writes 'item' (v5+), because
-- after this, rolling back to v4.x or earlier would break.
-- contract: requires-all-silos >= v5
UPDATE orders SET product_name = item WHERE product_name IS NULL;  -- final backfill (rows written during rollbacks)
ALTER TABLE orders ALTER COLUMN product_name SET NOT NULL;
ALTER TABLE orders DROP COLUMN item;
