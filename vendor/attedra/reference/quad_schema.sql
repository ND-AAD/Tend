-- Attedra 0.3.0 development native storage contract for a NEW schema only.
-- This is the physical identity and source-format layer. The triple Session
-- must never be pointed at these tables. A native writer must also validate
-- referenced quads, option roles, controls, lifecycle and transitions.
CREATE TABLE items (
    id text PRIMARY KEY,
    kind text NOT NULL,
    label text,
    definition jsonb NOT NULL DEFAULT '{}'::jsonb,
    origin_format text NOT NULL CHECK (origin_format IN ('0.1.0','0.2.0','0.3.0')),
    CHECK (jsonb_typeof(definition) = 'object')
);

CREATE TABLE connections (
    from_id text NOT NULL REFERENCES items (id),
    to_id text NOT NULL REFERENCES items (id),
    properties jsonb NOT NULL,
    origin_format text NOT NULL CHECK (origin_format IN ('0.1.0','0.2.0','0.3.0')),
    PRIMARY KEY (from_id, to_id),
    CHECK (jsonb_typeof(properties) = 'object')
);

CREATE TABLE assertions (
    item_id text NOT NULL REFERENCES items (id),
    context_id text NOT NULL REFERENCES items (id),
    source_id text NOT NULL REFERENCES items (id),
    option_id text REFERENCES items (id),
    origin_format text NOT NULL CHECK (origin_format IN ('0.1.0','0.2.0','0.3.0')),
    "values" jsonb NOT NULL,
    recorded_at timestamptz,
    recorded_by text,
    -- Physical replay metadata, never used to order simultaneous effective events.
    admission bigint UNIQUE CHECK (admission > 0),
    receipt jsonb,
    CHECK ((admission IS NULL) = (receipt IS NULL)),
    CHECK (receipt IS NULL OR jsonb_typeof(receipt) = 'object'),
    UNIQUE NULLS NOT DISTINCT (item_id, context_id, source_id, option_id),
    CHECK (origin_format <> '0.1.0' OR option_id IS NULL),
    -- A removal is a JSON null. SQL NULL is never a submitted value.
    CHECK (jsonb_typeof("values") = 'object'
        OR (origin_format <> '0.1.0' AND jsonb_typeof("values") = 'null'))
);

CREATE INDEX assertions_option_subject_idx ON assertions (option_id, item_id, source_id);
CREATE INDEX assertions_context_idx ON assertions (context_id);
CREATE INDEX assertions_source_idx ON assertions (source_id);
CREATE INDEX connections_to_idx ON connections (to_id);
CREATE INDEX assertions_values_gin ON assertions USING gin ("values" jsonb_path_ops);


-- Latest addressed history can be read without loading the admission account.
CREATE INDEX assertions_latest_work ON assertions
    (item_id, (("values"->>'revision')::bigint) DESC)
    WHERE source_id='@attedra/history' AND option_id IS NULL;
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
