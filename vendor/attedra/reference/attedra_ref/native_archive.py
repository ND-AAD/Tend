"""Recovery in a new empty schema. No destructive in-place conversion."""

from datetime import timezone
from hmac import compare_digest

from psycopg.errors import LockNotAvailable

from . import adapter
from .errors import WriteError
from .native import NativeSession, require
from .native_codec import digest
from .values import parse_json_text, to_json_text

FORMAT = "attedra-native-0.3-dev1"
TABLES = {
    "items": "id,kind,label,definition",
    "connections": "from_id,to_id,properties",
    "assertions": 'item_id,context_id,source_id,"values",recorded_at,recorded_by',
}


def _snapshot(conn, native):
    result = {}
    for name, base in TABLES.items():
        fields = base.replace("definition", "definition::text").replace(
            "properties", "properties::text"
        )
        fields = fields.replace('"values"', '"values"::text')
        if native:
            fields += ",origin_format"
            if name == "assertions":
                fields += ",option_id,admission,receipt::text"
        rows = []
        for row in conn.execute(f"SELECT {fields} FROM {name}"):
            data = list(row)
            if name == "assertions" and data[4] is not None:
                data[4] = data[4].astimezone(timezone.utc).isoformat()
            rows.append(data)
        result[name] = sorted(rows, key=to_json_text)
    return result


def _write(conn, rows, native):
    with conn.cursor() as cur:
        for name, fields in TABLES.items():
            if not rows[name]:
                continue
            if native:
                fields += ",origin_format"
                if name == "assertions":
                    fields += ",option_id,admission,receipt"
            slots = ",".join(["%s"] * len(fields.split(",")))
            cur.executemany(
                f"INSERT INTO {name} ({fields}) VALUES ({slots})", rows[name]
            )


def _lock(conn, empty=False):
    mode = "EXCLUSIVE" if empty else "SHARE"
    try:
        conn.execute(f"LOCK TABLE assertions,items,connections IN {mode} MODE NOWAIT")
    except LockNotAvailable as exc:
        raise WriteError("store_busy") from exc
    if empty:
        for name in TABLES:
            require(
                conn.execute(f"SELECT 1 FROM {name} LIMIT 1").fetchone() is None,
                "destination_not_empty",
            )


def _check_layout(conn, native):
    """Check both ends before a triple projection can discard quad evidence."""
    for name, fields in TABLES.items():
        columns = {
            c.name for c in conn.execute(f"SELECT * FROM {name} LIMIT 0").description
        }
        base = set(fields.replace('"', "").split(","))
        if native:
            base.add("origin_format")
            if name == "assertions":
                base.update(("option_id", "admission", "receipt"))
            # Native schemas may also have disposable acceleration metadata.
            require(base <= columns, "schema_mismatch")
        else:
            require(base == columns, "schema_mismatch")


def export_archive(conn):
    """Pin the returned digest separately in a trusted channel before transport."""
    with conn.transaction():
        _lock(conn)
        require(not NativeSession(conn).audit()["differences"])
        archive = dict(
            format=FORMAT, comparison="literal-typed-v1", tables=_snapshot(conn, True)
        )
        return archive, digest(archive)


def restore_archive(conn, archive, *, trusted_sha256):
    """Verify transport-independent full record receipts, then replay before commit."""
    try:
        require(
            set(archive) == {"format", "comparison", "tables"}
            and archive["format"] == FORMAT
            and archive["comparison"] == "literal-typed-v1"
            and set(archive["tables"]) == set(TABLES)
        )
        canonical = {
            **archive,
            "tables": {
                k: sorted(v, key=to_json_text) for k, v in archive["tables"].items()
            },
        }
        require(compare_digest(trusted_sha256, digest(canonical)))
        with conn.transaction():
            _lock(conn, True)
            _write(conn, archive["tables"], True)
            require(canonical["tables"] == _snapshot(conn, True))
            # Indexes and checkpoints are derived locally, never trusted from transport.
            NativeSession(conn).rebuild_indexes()
            audit = NativeSession(conn).audit()
            require(not any(audit.values()))
            return audit
    except Exception as exc:
        if isinstance(exc, WriteError) and exc.code in (
            "destination_not_empty",
            "store_busy",
        ):
            raise
        raise WriteError("admission_unverified") from exc


def _convert(name, row, reverse):
    base = list(row)
    if reverse:
        suffix = (
            [adapter.LEGACY, None, None, None]
            if name == "assertions"
            else [adapter.LEGACY]
        )
        require(row[-len(suffix) :] == suffix, "native_history_requires_reconciliation")
        base = base[: -len(suffix)]
    if name == "assertions":
        record = dict(
            item=row[0], context=row[1], source=row[2], values=parse_json_text(row[3])
        )
        if reverse:
            record.update(option=None, origin_format=adapter.LEGACY)
    elif name == "items":
        record = dict(id=row[0], kind=row[1], definition=parse_json_text(row[3]))
    else:
        record = {"from": row[0], "to": row[1], "properties": parse_json_text(row[2])}
    if reverse:
        record["origin_format"] = adapter.LEGACY
        record = adapter.to_legacy(record)["record"]
    else:
        record = adapter.from_legacy(record)
        base += (
            [adapter.LEGACY, None, None, None]
            if name == "assertions"
            else [adapter.LEGACY]
        )
    index, key = {
        "items": (3, "definition"),
        "connections": (2, "properties"),
        "assertions": (3, "values"),
    }[name]
    base[index] = to_json_text(record[key])
    return base


def copy_legacy(source, destination, *, reverse=False):
    """Copy source into an empty isolated schema, preserving even opaque extensions.

    An upgraded triple snapshot is read-only. Restore it to a legacy schema to
    run the matching Session. A native history cannot be flattened for recovery.
    """
    with source.transaction(), destination.transaction():
        _lock(source)
        _lock(destination, True)
        _check_layout(source, reverse)
        _check_layout(destination, not reverse)
        original = _snapshot(source, reverse)
        converted = {
            k: [_convert(k, row, reverse) for row in v] for k, v in original.items()
        }
        _write(destination, converted, not reverse)
        check = _snapshot(destination, not reverse)
        for name, rows in check.items():
            restored = sorted(
                [_convert(name, row, not reverse) for row in rows], key=to_json_text
            )
            expected = sorted(
                [_convert(name, row, not reverse) for row in converted[name]],
                key=to_json_text,
            )
            require(restored == expected, "migration_mismatch")
            for a, b in zip(restored, original[name], strict=True):
                i = 2 if name == "connections" else 3
                require(
                    a[:i] + a[i + 1 :] == b[:i] + b[i + 1 :]
                    and digest(parse_json_text(a[i])) == digest(parse_json_text(b[i])),
                    "migration_mismatch",
                )
        return {k: len(v) for k, v in check.items()}
