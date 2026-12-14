-- Rebuildable acceleration metadata, separate from the assertion payload and receipt.
-- Apply once to a 0.3.0.dev1 native schema in a transaction, then rebuild_indexes().
-- The only authoritative tables remain Items, Connections and Assertions.
ALTER TABLE items ADD COLUMN IF NOT EXISTS period_cache jsonb;
ALTER TABLE assertions ADD COLUMN IF NOT EXISTS dep_keys text[];
ALTER TABLE assertions ADD COLUMN IF NOT EXISTS isolated boolean NOT NULL DEFAULT false;

CREATE INDEX IF NOT EXISTS assertions_dependencies ON assertions USING gin (dep_keys)
    WITH (fastupdate = off);
CREATE INDEX IF NOT EXISTS assertions_effective ON assertions
    (((receipt->>'at')::numeric),admission) WHERE admission IS NOT NULL;
CREATE INDEX IF NOT EXISTS assertions_connected ON assertions (admission)
    WHERE admission IS NOT NULL AND NOT isolated;
CREATE INDEX IF NOT EXISTS assertions_unindexed ON assertions (admission)
    WHERE admission IS NOT NULL AND dep_keys IS NULL;
CREATE INDEX IF NOT EXISTS items_with_cache ON items (id) WHERE period_cache IS NOT NULL;
CREATE INDEX IF NOT EXISTS assertions_legacy_compat ON assertions (origin_format)
    WHERE origin_format='0.1.0';

-- If a record is repaired outside the writer, require a full verification before
-- skipping any unrelated assertions. The API also invalidates caches on removal.
CREATE OR REPLACE FUNCTION invalidate_admission() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    NEW.dep_keys := NULL;
    NEW.isolated := false;
    RETURN NEW;
END
$$;
CREATE OR REPLACE TRIGGER invalidate_admission
    BEFORE UPDATE OF item_id,context_id,source_id,option_id,origin_format,"values",admission,receipt
    ON assertions FOR EACH ROW EXECUTE FUNCTION invalidate_admission();
