"""Isolate fixtures and benchmarks from all caller-owned schemas."""

from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo, conninfo_to_dict

SCHEMAS = Path(__file__).resolve().parents[1]


@contextmanager
def scratch_store(dsn, *, native=False):
    """Yield a DSN limited to a newly created schema, including for reconnecting benchmarks."""
    name = "attedra_test_" + uuid4().hex
    options = conninfo_to_dict(dsn).get("options", "")
    scoped = make_conninfo(dsn, options=f"{options} -csearch_path={name},pg_temp")
    ident = sql.Identifier(name)
    with psycopg.connect(dsn) as owner:
        with owner.transaction():
            owner.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
            owner.execute(sql.SQL("SET LOCAL search_path TO {}, pg_temp").format(ident))
            filename = "quad_schema.sql" if native else "schema.sql"
            owner.execute((SCHEMAS / filename).read_text())
        try:
            yield scoped
        finally:
            owner.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(ident))
            owner.commit()
