"""Owner-controlled native projects. No Session or search path is shared across formats."""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from time import time_ns

from attedra_ref import adapter
from attedra_ref.agent_protocol import digest, public
from attedra_ref.design import Quad
from attedra_ref.errors import WriteError
from attedra_ref.native import NativeSession
from attedra_ref.values import iter_refs
from psycopg import sql
from psycopg.types.json import Jsonb

from .projector import SCHEMA_SQL
from .study import Study, statements, tick

READER_PROFILE = "attedra-native/0.3.2.dev1"


def _name(x):
    if not isinstance(x, str) or not x.strip() or x.startswith(("@attedra/", "tend:")):
        raise ValueError(f"Invalid project identifier: {x!r}")
    return x


@contextmanager
def account(app, project, *, create=False):
    """Open a named owner account under Tend's writer lock, including synchronization.

    Use transaction-local search_path and restore it even in a caller's transaction.
    The ledger never takes a schema identifier from the imported document.
    """
    _name(project)
    with app.projector.exclusive():
        app.projector.refresh()
        conn = app.conn
        with conn.transaction():
            row = conn.execute(
                "SELECT schema_id, settings, reader_profile FROM ledger.projects WHERE id=%s FOR UPDATE", (project,)
            ).fetchone()
            if not row:
                if not create:
                    raise ValueError(f"Unknown project: {project}")
                key, settings = (
                    uuid.uuid4(),
                    {"track": [], "labels": {}, "evidence": [], "owner": app.cfg.owner_id},
                )
                conn.execute(
                    "INSERT INTO ledger.projects (id, schema_id, settings, reader_profile) VALUES (%s,%s,%s,%s)",
                    (project, key, Jsonb(settings), READER_PROFILE),
                )
            else:
                key, settings, profile = row
                if settings["owner"] != app.cfg.owner_id:
                    raise WriteError("owner_mismatch")
            schema = sql.Identifier("tend_native_" + key.hex)
            if not row:
                conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
            previous = conn.execute("SHOW search_path").fetchone()[0]
            conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))
            if not row:
                conn.execute(SCHEMA_SQL.with_name("quad_schema.sql").read_text())
            original = json.dumps(settings, sort_keys=True)
            session = NativeSession(conn)
            if row and profile != READER_PROFILE:
                if profile is not None:
                    raise WriteError("unsupported_project_profile")
                # Never synchronize new evidence into an unverified old account.
                # Reindex only derived data. Failed replay rolls back the whole open.
                try:
                    session.rebuild_indexes()
                except WriteError as exc:
                    raise WriteError(
                        "project_upgrade_required",
                        "Project replay failed. Keep the original database and reader. "
                        "Check the dev2 export in an empty database with restore --from-dev2.",
                    ) from exc
                conn.execute("UPDATE ledger.projects SET reader_profile=%s WHERE id=%s", (READER_PROFILE, project))
                app.ledger.log("upgrade", "project_upgrade", READER_PROFILE, project=project)
            yield session, settings
            conn.execute("SELECT set_config('search_path', %s, true)", (previous,))
            if json.dumps(settings, sort_keys=True) != original:
                conn.execute("UPDATE ledger.projects SET settings=%s WHERE id=%s", (Jsonb(settings), project))


def sync(app, project, session, settings):
    """Preserve admissions across Tend re-reads. Correct the old facts in place in
    the corrected account, retaining exact originals and each frozen directive."""
    if not settings["track"]:
        return {}, []
    current, labels, notices = statements(app, settings["track"])
    seen = {Quad(*key): (signature, when) for key, signature, when in settings["evidence"]}
    changes = []
    for ref in sorted(set(seen) | set(current)):
        row = current.get(ref)
        signature = digest(row) if row else None
        if ref not in seen or signature != seen[ref][0]:
            changes.append((ref, row, signature))
    if changes:
        with session.batch():
            for ref, row, signature in changes:
                if ref not in seen:
                    row.submit(session, project, ref)
                    at = row.at
                else:
                    at = max(time_ns(), seen[ref][1] + 1)
                    correction = Quad(ref.item, "tend:" + uuid.uuid4().hex, "tend:corrections", None)
                    if row:
                        session.correct(correction, at, ref, values=row.values)
                    else:
                        session.correct(correction, at, ref, erroneous=True)
                seen[ref] = signature, at
        settings["evidence"] = [[list(q), sig, when] for q, (sig, when) in sorted(seen.items())]
    return labels, notices


def snapshot(app, project, session, settings, cutoff):
    labels, notices = sync(app, project, session, settings)
    return Study(session.snapshot(), project, tick(cutoff, cutoff=True), labels | settings["labels"], notices)


def _submit(session, project, entry):
    """Admit resolved records from a trusted owner file. Never accept the model as an issuer."""
    if not isinstance(entry, dict) or set(entry) != {"at", "record"}:
        raise ValueError("Each entry needs at and record")
    at, r = tick(entry["at"]), entry["record"]
    if not isinstance(r, dict) or set(r) != {"item", "context", "source", "option", "values"}:
        raise ValueError("Supply exactly the four coordinates and values")
    q = adapter.quad(r)
    for name in q:
        if name is not None:
            _name(name)
    body = adapter.from_native(r)["values"]
    if q.context.startswith("ev:") or (q.option is None and q.source.startswith(("corr:", "ghlog:"))):
        raise WriteError("reserved_correspondence")
    if body is not None and "@distribution" in body:
        if set(body) != {"@distribution"} or not isinstance(body["@distribution"], list):
            raise WriteError("invalid_issuance")
        people = body["@distribution"]
        if not all(isinstance(p, dict) and p.get("@ref") == "item" and p.get("id") for p in people):
            raise WriteError("invalid_audience")
        return session.issue(q, at, sorted({_name(p["id"]) for p in people}))
    # NativeSession.insert implements §13 controls. Decisions require an independent
    # review and a human command. An imported document cannot approve itself.
    if body and body.get("@action") == "direct_option":
        raise WriteError("review_required")
    if body and "@project" in body and body["@project"] != {"@ref": "item", "id": project}:
        raise WriteError("wrong_project")
    # A standalone ordinary value can use the indexed append path. Choose the
    # same representation inside a batch so retries retain their original identity.
    # Wire-only controls and embedded Assertion selectors need insert's resolution.
    if (
        body
        and not any(k.startswith("@") for k in body)
        and not any(ref["@ref"] == "assertion" for ref in iter_refs(body))
    ):
        return session.state(q, at, body)
    return session.insert(r, at=at)


def ingest(app, project, document):
    if not isinstance(document, dict) or not document or document.keys() - {"track", "labels", "entries"}:
        raise ValueError("Expected track, labels and/or entries")
    track, labels, entries = (
        document.get(k, default) for k, default in [("track", []), ("labels", {}), ("entries", [])]
    )
    if not isinstance(track, list) or not isinstance(labels, dict) or not isinstance(entries, list):
        raise ValueError("Invalid project file")
    with account(app, project, create=True) as (session, settings):
        for name in track:
            if not app.ledger.item(_name(name)):
                raise ValueError(f"Unknown Tend item: {name}")
        settings["track"] = sorted(set(settings["track"] + track))
        settings["labels"].update({_name(k): _name(v) for k, v in labels.items()})
        _, notices = sync(app, project, session, settings)
        if len(entries) == 1:
            refs = [_submit(session, project, entries[0])]
        else:
            with session.batch():
                refs = [_submit(session, project, entry) for entry in entries]
        return public(
            dict(
                project=project,
                tracked=settings["track"],
                records=refs,
                notices=notices,
                maintenance=session.last_maintenance,
            )
        )


def review(app, project, option, at, *, approve_digest=None):
    """Compare the full proposed difference and alternatives before freezing any duty."""
    when = tick(at)
    with account(app, project) as (session, settings):
        if approve_digest is not None:
            # An interrupted acknowledgement may be retried after the line has closed.
            if not isinstance(approve_digest, str):
                raise WriteError("invalid_digest")
            previous = Quad(project, "tend:decision:" + approve_digest, "tend:owner", None)
            try:
                event = session.exact(previous)
            except WriteError as exc:
                if exc.code != "not_found":
                    raise
            else:
                if event.at != when or event.data.line != option:
                    raise WriteError("stale_basis")
                return public(
                    dict(directive=previous, digest=approve_digest, adoption=session.adoption(previous, when))
                )
        study = snapshot(app, project, session, settings, at)
        study.at = when
        design = study.design
        if design.standing(option, when) != "open":
            raise WriteError("line_closed")
        changes = design.difference(option, when)
        if not changes:
            raise WriteError("empty_difference")
        if design._line(option, when)["combination"]:
            frame = {"mode": "preview", "members": sorted(design._parents(option))}
        else:
            frame = {"mode": "option", "option": option}
        trial = study.compare({"mode": "base"}, frame)
        package = public(
            dict(
                project=project,
                owner=app.cfg.owner_id,
                option=option,
                at=at,
                changes=changes,
                comparison=trial,
                revision=digest(design._events),
                labels=study.labels,
            )
        )
        checksum = digest(package)
        if approve_digest is None:
            return {"review": package, "digest": checksum}
        if checksum != approve_digest:
            raise WriteError("stale_basis")
        if study.notices or not trial["chains"]["complete"] or trial["chains"]["ambiguous"]:
            raise WriteError("incomplete_review")
        ref = Quad(project, "tend:decision:" + checksum, "tend:owner", None)
        with session.batch():
            session.issue(Quad(ref.source, ref.context, ref.source, None), when, [app.cfg.owner_id])
            session.direct(ref, when, option, requires=changes)
        app.ledger.log(
            "owner",
            "direct_option",
            None,
            project=project,
            digest=checksum,
            option=option,
            directive=public(ref),
        )
        return public(dict(directive=ref, digest=checksum, adoption=session.adoption(ref, when)))


def change_decision(app, project, checksum, at, *, duty=None):
    """Release one unmet requirement, or withdraw the decision's support as a whole."""
    when = tick(at)
    with account(app, project) as (session, settings):
        sync(app, project, session, settings)
        target = Quad(project, "tend:decision:" + checksum, "tend:owner", None)
        status = session.adoption(target, when)
        op = "cancel" if duty is None else "release"
        context = "tend:" + op + ":" + digest([checksum, duty, when])
        ref = Quad(project, context, "tend:owner", None)
        try:
            session.exact(ref)
        except WriteError as exc:
            if exc.code != "not_found":
                raise
        else:
            return public(status)
        with session.batch():
            session.issue(Quad(ref.source, context, ref.source, None), when, [app.cfg.owner_id])
            if duty is None:
                session.cancel(ref, when, target)
            else:
                if type(duty) is not int or not 1 <= duty <= len(status["duties"]):
                    raise ValueError("Select the duty number from the decision, starting at 1")
                need, state, _ = status["duties"][duty - 1]
                if state != "outstanding" or status["standing"] == "withdrawn":
                    raise WriteError("not_outstanding")
                if session.outstanding(when, project).get(need.expectation) != {target}:
                    raise WriteError("shared_duty")
                session.release(ref, when, need.expectation)
        app.ledger.log("owner", op, None, project=project, directive=public(target), duty=duty, at=at)
        return public(session.adoption(target, when))


def archive(app, project):
    """Include the import cursor. Keep the returned checksum outside the archive."""
    from attedra_ref.native_archive import export_archive

    with account(app, project) as (session, settings):
        sync(app, project, session, settings)
        native, checksum = export_archive(session.conn)
        bundle = dict(
            format="tend-project/1",
            project=project,
            owner=app.cfg.owner_id,
            settings=settings,
            native=native,
            native_sha256=checksum,
        )
        return bundle, digest(bundle)


def restore(app, bundle, trusted_sha256, *, from_dev2=False):
    """Restore to an unused name in a database with the corresponding owner ledger."""
    from attedra_ref.native_archive import restore_archive

    if (
        not isinstance(bundle, dict)
        or not isinstance(bundle.get("settings"), dict)
        or bundle["settings"].get("owner") != app.cfg.owner_id
        or bundle.get("format") != "tend-project/1"
        or bundle.get("owner") != app.cfg.owner_id
        or digest(bundle) != trusted_sha256
    ):
        raise WriteError("unverified_archive")
    project = bundle["project"]
    with app.projector.exclusive():
        if project in app.projects():
            raise WriteError("destination_not_empty")
        with account(app, project, create=True) as (session, settings):
            settings.update(bundle["settings"])
            if settings["track"]:
                current, _, _ = statements(app, settings["track"])
                expected = {Quad(*q): sig for q, sig, _ in settings["evidence"] if sig}
                if expected != {q: digest(row) for q, row in current.items()}:
                    raise WriteError("ledger_mismatch")
            native, checksum = bundle["native"], bundle["native_sha256"]
            if from_dev2:
                from .upgrade import convert_dev2

                native, checksum, changes = convert_dev2(session.conn, native, checksum, project)
            audit = restore_archive(session.conn, native, trusted_sha256=checksum)
            if from_dev2:
                app.ledger.log(
                    "upgrade", "restore_dev2", READER_PROFILE, project=project,
                    original=trusted_sha256, native_sha256=checksum, **changes,
                )
            return audit


@contextmanager
def proposal_host(app, project, principal, authorize):
    """Trusted integrations only. The authenticated host provides its own live grant.

    Call decide and issue in separate contexts. This transaction never waits for a
    person or a model, and an exception cannot commit half an operation.
    """
    from attedra_ref.agent_issuance import ProposalHost

    def bound(user, operation, target):
        expected = None if operation == "install" else project
        return target == expected and user == principal and authorize(user, operation, target) is True

    if not bound(principal, "read", project):
        raise WriteError("unavailable")
    with account(app, project) as (session, settings):
        _, notices = sync(app, project, session, settings)
        if notices:
            raise WriteError("incomplete_review")
        yield ProposalHost(session, principal, bound, schema="ledger")
