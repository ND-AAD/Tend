"""Projection of the ledger into an Attedra store (SPEC §5, §8.2).

Every record goes through attedra_ref.api.Session. Appending a message writes into the live
projection schema; a rebuild replays the whole ledger into a fresh schema, checks it with the
transition check (9.5.8), and swaps it in (deviations D1 to D3 live here, at the boundary)."""
from __future__ import annotations

import functools
import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

import attedra_ref.api
from attedra_ref.api import Session
from attedra_ref.values import compact_id
from psycopg.errors import DependentObjectsStillExist

from . import ids, instants, wire
from .config import Config
from .ledger import Claim, Ledger

SCHEMA_SQL = Path(attedra_ref.api.__file__).resolve().parents[1] / "schema.sql"
# Session retains the triple store. This is the rule set used to maintain its transitions.
PROJECTION_PROFILE = "attedra-base/0.3.2.dev1"
_PREVIOUS_PROFILE = "attedra-base/0.2.0"
_SCHEMA = re.compile(r"proj_[1-9][0-9]{0,57}")  # PostgreSQL identifiers are at most 63 bytes


def R(id: str) -> dict:
    return {"@ref": "item", "id": id}


def aref(item: str, context: str, source: str, prop: str | None = None) -> dict:
    r = {"@ref": "assertion", "item": item, "context": context, "source": source}
    if prop:
        r["property"] = prop
    return r


class RebuildFailed(Exception):
    def __init__(self, message: str, culprit: str | None = None) -> None:
        super().__init__(message)
        self.culprit = culprit       # the ledger message or owner act being replayed, if any


MAX_QUARANTINE = 5     # records one rebuild may set aside before it gives up

LOCK_KEY = 0x7E4D0001  # the advisory lock serialising every command on one ledger (SPEC §8.2)


def holding(projector_of):
    """Run the decorated call inside `Projector.exclusive()`; `projector_of` gets the call's arguments."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **k):
            with projector_of(*a, **k).exclusive():
                return fn(*a, **k)
        return wrapper
    return deco


_self = holding(lambda self, *a, **k: self)


class Busy(RuntimeError):
    """Another Tend command holds the ledger. Nothing was recorded; run the command again."""


class Projector:
    def __init__(self, conn, ledger: Ledger, config: Config) -> None:
        self.conn = conn
        self.ledger = ledger
        self.config = config
        self.session = Session(conn)
        self._current: str | None = None
        self._held = 0
        self.lock_wait = float(os.environ.get("TEND_LOCK_WAIT", "300"))

    # -- one command at a time (SPEC §8.2) ------------------------------------------------------
    @contextmanager
    def exclusive(self):
        """Hold the ledger for one command: every write to the ledger, append, rebuild and list
        read runs inside it. Session-level, so a killed process releases it; re-entrant within one
        process. On taking it, follow the projection another command may have swapped in."""
        if self._held:
            self._held += 1
            try:
                yield
            finally:
                self._held -= 1
            return
        deadline = time.monotonic() + self.lock_wait
        with self.conn.cursor() as c:
            while not c.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:
                if time.monotonic() >= deadline:
                    raise Busy(f"another Tend command has held the ledger for {self.lock_wait:.0f}s")
                time.sleep(0.05)
        self._held = 1
        try:
            state = dict(self.ledger._q("SELECT key, value FROM ledger.meta "
                                        "WHERE key IN ('projection_schema', 'projection_profile')"))
            current = state.get("projection_schema")
            profile = state.get("projection_profile")
            if profile is not None and (profile not in (PROJECTION_PROFILE, _PREVIOUS_PROFILE) or current is None):
                raise RebuildFailed(f"Unsupported projection profile or missing schema: {profile!r}")
            if current is not None and current != getattr(self, "schema", None):
                self._use(current)
            yield
        finally:
            self._held = 0
            if not self.conn.closed:
                with self.conn.cursor() as c:
                    c.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))

    # -- schema management -------------------------------------------------------------------
    def _use(self, schema: str, *, creating: bool = False) -> None:
        if not _SCHEMA.fullmatch(schema):
            raise RebuildFailed(f"Invalid projection schema: {schema!r}")
        with self.conn.transaction(), self.conn.cursor() as c:
            c.execute(f'SET search_path TO "{schema}"')
            if c.execute("SELECT current_schema()").fetchone()[0] != schema:
                raise RebuildFailed(f"Missing projection schema: {schema}")
            if not creating:
                # A numeric suffix alone does not identify a Tend store.
                tables = c.execute("SELECT count(*) FROM pg_class WHERE relnamespace = %s::regnamespace "
                                   "AND relkind = 'r' AND relname IN ('items', 'assertions', 'connections')",
                                   (schema,)).fetchone()[0]
                if tables != 3 or not c.execute(f'SELECT 1 FROM "{schema}".items WHERE id=%s AND kind=%s',
                                                (ids.SCOPE, "scope")).fetchone():
                    raise RebuildFailed(f"Not a Tend projection: {schema}")
        self.schema = schema

    def _create(self, old: str | None) -> str:
        """Allocate an unused name inside the caller's transaction. Never replace a collision."""
        n = int(old.split("_")[1]) + 1 if old else 1
        with self.conn.cursor() as c:
            while True:
                schema = f"proj_{n}"
                if not _SCHEMA.fullmatch(schema):
                    raise RebuildFailed("Projection schema identifier exhausted")
                if not c.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,)).fetchone():
                    break
                n += 1
            c.execute(f'CREATE SCHEMA "{schema}"')
            self._use(schema, creating=True)
            c.execute(SCHEMA_SQL.read_text())
        self._fixed()
        return schema

    def _activate(self, schema: str) -> None:
        self.ledger.set_meta("projection_schema", schema)
        self.ledger.set_meta("projection_profile", PROJECTION_PROFILE)

    def _differences(self) -> list:
        check = self.session.read("transition_check", {"frame": {"scope": ids.SCOPE}})
        if check.get("unverified") != [] or not isinstance(check.get("differences"), list):
            raise RebuildFailed("Attedra could not verify all projection transitions")
        return check["differences"]

    def _check_legacy_ids(self) -> None:
        # Every triple coordinate and connection endpoint references items.id.
        # Check before interpreting compact addresses or attempting a replay.
        with self.conn.cursor(name="tend_upgrade_ids") as cursor:
            cursor.execute("SELECT id FROM items")
            for (identifier,) in cursor:
                if not compact_id(identifier):
                    raise RebuildFailed(
                        f"Invalid legacy base ID {identifier!r}. Attedra reserves |, #, ^support: and ->. "
                        "Keep the original projection and reconcile the ID with the previous reader."
                    )

    @_self
    def initialise(self) -> None:
        """Create a projection or audit an older reader's store once under the ledger lock."""
        old = self.ledger.meta("projection_schema")
        if old is None:
            with self.conn.transaction():
                self._activate(self._create(None))
            return
        profile = self.ledger.meta("projection_profile")
        if profile == PROJECTION_PROFILE:
            return
        # Unstamped and 0.2.0 stores share the DDL but may have different transitions.
        # Do not quarantine new failures or discard the pre-upgrade schema.
        try:
            with self.conn.transaction():
                self._check_legacy_ids()
                differences = self._differences()
                self.ledger.set_meta("legacy_projection_schema", old)
                if differences:
                    self._rebuild_once("upgrade", "Attedra transition differences")
                else:
                    self._activate(old)
                self.ledger.log("upgrade", "projection_upgrade", PROJECTION_PROFILE, previous=old,
                                previous_profile=profile,
                                schema=self.schema, differences=len(differences))
        except BaseException:
            self.schema = old  # PostgreSQL rolled back SET search_path with the DDL
            raise

    # -- primitives ------------------------------------------------------------------------------
    def item(self, id: str, kind: str, label: str | None = None, definition: dict | None = None) -> None:
        self.session.create_item(id, kind, label, definition)

    def event(self, id: str, at: str) -> None:
        self.item(id, "event", None, {"@context": {"role": "event", "at": at}})

    def write(self, item: str, context: str, source: str, values: dict, by: str = "tend") -> dict:
        return self.session.assert_(item, context, source, json.dumps(values, sort_keys=True), recorded_by=by)

    def _fixed(self) -> None:
        self.event(ids.SETUP_CONTEXT, self.config.setup_at)
        self.event(ids.ELIGIBILITY_CONTEXT, ids.EPOCH)
        self.item(ids.CONFIG_SOURCE, "config")
        self.item(ids.OWNER_REVIEW, "review_log")
        self.item(ids.SCOPE, "scope")
        self.item(self.config.owner_id, "person")

    def _subject(self, subject_id: str) -> str:
        root = self.ledger.root(subject_id)
        it = self.ledger.item(root)
        self.item(root, it["kind"] if it else "thing", it["label"] if it else None)
        return root

    def _person(self, pid: str) -> str:
        pid = self.config.owner_for(pid)
        self.item(pid, "person")
        return pid

    def _elig(self, person: str) -> str:
        e = ids.elig(person)
        self.item(e, "eligibility", None, {"@eligibility": True})
        self.write(e, ids.ELIGIBILITY_CONTEXT, ids.CONFIG_SOURCE, {"@eligible": {"party": R(person)}})
        return e

    # -- one message (SPEC §5.2 to §5.5) ---------------------------------------------------------
    def project_message(self, message_id: str) -> None:
        m = self.ledger.message(message_id)
        E = ids.event(m["provider"], m["provider_id"])
        S = m["stream_id"]
        producer = self._person(m["producer_id"])
        recipients = [self._person(r) for r in m["recipients"]]
        self.event(E, m["sent_at"])
        self.item(S, "event_log" if S.startswith("ghlog:") else "correspondence")
        self.write(S, E, S, {"@producer": R(producer), "@distribution": [R(r) for r in recipients],
                             "message_id": m["provider_id"], "provider": m["provider"],
                             "artifact": m["artifact"]})
        thread = m["thread_id"]
        if thread:
            self.item(thread, "thread")
        claims = self.ledger.claims_of(message_id)
        statements: dict[str, dict] = {}
        for c in claims:
            subject = self._subject(c.subject_id)
            if thread:
                self.session.connect(thread, subject, m["sent_at"])
            self.session.connect(ids.SCOPE, subject, m["sent_at"])
            if c.kind == "statement":
                vals = statements.setdefault(subject, {})
                if c.property in vals:
                    self.ledger.drop_claim(c.id, "projector", "duplicate property in one message")
                    continue
                vals[c.property] = c.value
        for subject, vals in statements.items():
            self.write(subject, E, S, vals)
        for c in claims:
            if c.kind == "commitment":
                self._commitment(c, m, E, S)
            elif c.kind == "withdrawal":
                self._withdrawal(c, m, E, S)

    def expectation_ref(self, c: Claim) -> dict:
        return aref(self.ledger.root(c.subject_id), ids.expctx(c.id), ids.elig(self.config.owner_for(c.obligated_id)))

    def _commitment(self, c: Claim, m: dict, E: str, S: str) -> None:
        obligated = self._person(c.obligated_id)
        party = self._person(c.party_id or c.obligated_id)
        elig = self._elig(obligated)
        timing = {"type": "by", "instant": c.deadline} if c.deadline else {"type": "any"}
        ctx = ids.expctx(c.id)
        self.item(ctx, "expectation_context", None, {"@context": {"role": "expectation", "timing": timing,
                                                                   "fresh": True}})
        subject = self.ledger.root(c.subject_id)
        value = {"@ask": True} if c.form == "ask" else c.value
        self.write(subject, ctx, elig, {c.property: value})
        self.item(ids.act(c.id), "commitment")
        self.write(ids.act(c.id), E, S, {
            "@action": "establish", "@targets": [aref(subject, ctx, elig)], "@party": R(party),
            "@issuance": R(E), "@basis": [m["artifact"]]})

    def _withdrawal(self, c: Claim, m: dict, E: str, S: str) -> None:
        target = self.ledger.successor(c.value["claim"])
        tc = self.ledger.claim(target) if target else None
        if tc is None or tc.kind != "commitment":
            self.ledger.log("projector", "withdrawal_skipped", "target commitment not active", claim=c.id)
            return
        self.item(ids.act(c.id), "withdrawal")
        self.write(ids.act(c.id), E, S, {
            "@action": "withdraw", "@targets": [self.expectation_ref(tc)],
            "@party": R(self._person(c.party_id)), "@issuance": R(E), "@basis": [m["artifact"]]})

    # -- owner acts (SPEC §8.3, deviation D3) ---------------------------------------------------
    @_self
    def project_owner_act(self, a: dict) -> bool:
        target = self.ledger.successor(a["target"].get("claim", ""))
        tc = self.ledger.claim(target) if target else None
        if tc is None or tc.kind != "commitment":
            self.ledger.log("projector", "owner_act_dropped", "target no longer exists", act=a["id"])
            return False
        item, ctx = ids.owner_act(a["id"])
        self.event(ctx, a["at"])
        self.item(item, "owner_act")
        values: dict = {"@targets": [self.expectation_ref(tc)], "@party": R(self.config.owner_id)}
        if a["kind"] == "snooze":
            values["@action"] = "ignore"
            if a["until"]:
                values["@until"] = a["until"]
        elif a["kind"] == "withdraw":
            values["@action"] = "withdraw"
        else:
            raise ValueError(a["kind"])
        if a.get("note"):
            values["note"] = a["note"]
        self.write(item, ctx, ids.OWNER_REVIEW, values, by="owner")
        return True

    # -- appending one message (SPEC §8.2, last paragraph) ---------------------------------------
    @_self
    def append(self, message_id: str) -> None:
        """Project one newly committed message into the live store (SPEC §8.2, last paragraph).

        Reads at "now" are correct after an append in every case. Two cases leave historical reads
        differing from a rebuild, and mark the store stale so that the next batch `rebuild()` repairs
        them: a message older than one already projected (Connections keep their first-seen
        instant), and a failed append, which re-raises after marking; the ledger keeps the message,
        so nothing is lost and a replay of the same input is a no-op."""
        m = self.ledger.message(message_id)
        latest = self.ledger.meta("latest_sent_at")
        try:
            self.project_message(message_id)
        except Exception:
            self.ledger.mark_stale(f"append of {message_id} failed")
            raise
        # an interruption before this line (a kill, KeyboardInterrupt) leaves the message recorded
        # as unprojected in the ledger, so the next refresh rebuilds
        self.ledger.mark_projected(message_id)
        if latest and instants.sort_key(m["sent_at"]) < instants.sort_key(latest):
            self.ledger.mark_stale(f"message {message_id} arrived out of order")
        else:
            self.ledger.set_meta("latest_sent_at", m["sent_at"])

    @_self
    def refresh(self, agent: str = "tend") -> str | None:
        """Rebuild if the ledger has changes the store does not show yet: a pending rewrite
        (stale) or a message whose append did not complete (unprojected)."""
        if self.ledger.meta("stale") == "1":
            return self.rebuild(agent, self.ledger.meta("stale_reason") or "stale")
        if self.ledger.unprojected():
            return self.rebuild(agent, "messages not yet projected")
        return None

    @_self
    def settle(self, agent: str = "tend") -> None:
        """Before a rewrite: make the store show every recorded message, so that the rebuild
        applying the rewrite compares against a projection that held everything (the visibility
        invariant's premise, §8.2). Pending rewrites are left for that rebuild."""
        if self.ledger.unprojected():
            self.rebuild(agent, "messages not yet projected")

    # -- quarantine (SPEC §8.2) ----------------------------------------------------------------
    def quarantined(self) -> dict[str, str]:
        """Ledger records a rebuild set aside because they could not be projected, with why."""
        return json.loads(self.ledger.meta("quarantine") or "{}")

    def quarantine(self, record_id: str, why: str, agent: str = "tend") -> None:
        q = self.quarantined()
        q[record_id] = why[:500]
        self.ledger.set_meta("quarantine", json.dumps(q, sort_keys=True))
        self.ledger.log(agent, "quarantined", why[:2000], record=record_id)

    @_self
    def release_quarantine(self, agent: str = "owner") -> list[str]:
        """Try the set-aside records again at the next rebuild (after a fix)."""
        q = list(self.quarantined())
        if q:
            self.ledger.set_meta("quarantine", "{}")
            self.ledger.mark_stale("quarantine released")
            self.ledger.log(agent, "quarantine_released", None, records=q)
        return q

    # -- rebuild (SPEC §8.2) -------------------------------------------------------------------
    @_self
    def rebuild(self, agent: str = "tend", reason: str = "") -> str:
        """Invariant: one record that cannot be projected costs that record, never the list. A
        replay that fails on a message or owner act sets it aside (quarantine, shown on the list)
        and tries again; any other failure keeps the previous projection in use."""
        for attempt in range(MAX_QUARANTINE + 1):
            try:
                return self._rebuild_once(agent, reason)
            except RebuildFailed as e:
                if e.culprit is None or attempt == MAX_QUARANTINE:
                    raise
                self.quarantine(e.culprit, str(e), agent)
        raise AssertionError("unreachable")

    # -- what a rewrite changed (SPEC §8.2, the visibility invariant) -----------------------
    def open_now(self) -> dict[str, str]:
        """Open and upcoming expectations at "now": claim id to subject."""
        r = self.session.read("what_remains", {"frame": {"scope": ids.SCOPE, "cutoff": "now"},
                                               "attention_filter": "ignore"})
        out = {}
        for e in r.get("open", []) + r.get("upcoming", []):
            if e.get("kind") != "expectation":
                continue
            unit = wire.base_ref(e["unit"])
            out[unit["context"].removeprefix("expctx:")] = unit["item"]
        return out

    def _why(self, since: int) -> list[str]:
        """The rewrites recorded since revision `since`, in words."""
        out = []
        for r in self.ledger.revisions():
            if r["id"] <= since:
                continue
            d, a = r["detail"], r["action"]
            if a == "supersede_claim":
                c = self.ledger.claim(d.get("claim", ""))
                subj = (d.get("changes") or {}).get("subject_id")
                if c and subj:
                    it = self.ledger.item(subj) or {}
                    out.append(f'I re-read "{c.quote or c.property}" as about {it.get("label") or subj}')
                else:
                    out.append(r["reason"] or "I corrected a reading")
            elif a == "merge_items":
                lab = lambda i: (self.ledger.item(i) or {}).get("label") or i
                out.append(f"I merged {lab(d['absorbed'])} into {lab(d['survivor'])}")
            elif a == "unmerge_items":
                out.append(f"I separated {(self.ledger.item(d['item']) or {}).get('label') or d['item']} again")
            elif a == "drop_claim":
                out.append(f"I dropped a reading ({r['reason']})")
            elif a == "quarantined":
                out.append("a record could not be stored and was set aside")
            elif a == "quarantine_released":
                out.append("I retried the records set aside earlier")
            elif a == "rederived":
                out.append("a GitHub event arrived out of order and I re-read its pull request or issue")
        return list(dict.fromkeys(out))

    def _record_changes(self, before: dict[str, str], after: dict[str, str], since: int, agent: str) -> None:
        """Invariant: no automated rewrite ends or moves an open obligation without a visible
        entry. Every live append and owner act is already in the old projection, so what differs
        between the old and the new at "now" is exactly what the rewrites did. Each difference is
        logged `obligation_changed`, and the list shows it (§10)."""
        why = self._why(since) or ["a rebuild"]

        def same_obligation(c):
            x = self.ledger.claim(c)
            return x and (self.ledger.root(x.subject_id), x.property, x.obligated_id, x.party_id)
        # a request ended and the same obligation opened by another claim (a re-derived GitHub
        # event, Z3) is unchanged for the owner
        reopened = {same_obligation(c) for c in after if c not in before}
        # the owner's own withdrawals are not rewrites (an act a kill left unprojected, Z4)
        withdrawn = {a["target"].get("claim") for a in self.ledger.owner_acts() if a["kind"] == "withdraw"}
        for cid, subject in before.items():
            now = self.ledger.successor(cid)
            if now not in after and (same_obligation(cid) in reopened or {cid, now} & withdrawn):
                continue
            # A corrected request can move onto an Item whose evidence already fulfils it.
            # The successor then exists in the ledger but not in the open list.
            destination = after.get(now)
            if destination is None and now and now != cid:
                destination = self.ledger.root(self.ledger.claim(now).subject_id)
            if destination and destination != self.ledger.root(subject):
                self.ledger.log(agent, "obligation_changed", "; ".join(why), claim=cid, now_claim=now,
                                change="moved", was_subject=subject, now_subject=destination, ended=now not in after)
            elif now not in after:
                self.ledger.log(agent, "obligation_changed", "; ".join(why), claim=cid, now_claim=now,
                                change="closed", was_subject=subject)

    def _rebuild_once(self, agent: str, reason: str) -> str:
        old = self.ledger.meta("projection_schema")
        self._current = None
        try:
            # Current Attedra reads use savepoints. Include the DDL and replay in the swap
            # transaction so a failed or interrupted build cannot leave a partial schema.
            with self.conn.transaction():
                before = self.open_now() if old else {}
                since = max([r["id"] for r in self.ledger.revisions("rebuild")] or [0])
                new = self._create(old)
                self._replay()
                differences = self._differences()
                if differences:
                    raise RebuildFailed(json.dumps(differences)[:2000])
                after = self.open_now()
                self._activate(new)
                self.ledger.set_meta("stale", "0")
                self.ledger.mark_projected()
                self.ledger.set_meta("stale_reason", "")
                self._record_changes(before, after, since, agent)
                self.ledger.log(agent, "rebuild", reason or None, schema=new)
                if old and old != self.ledger.meta("legacy_projection_schema"):
                    self._retire(old)
        except BaseException as e:
            self.schema = old  # the transaction also restored the previous search path
            if not isinstance(e, Exception):
                raise
            message = f"{type(e).__name__}: {e}"
            self.ledger.log(agent, "rebuild_failed", message[:2000], record=self._current)
            raise RebuildFailed(message, self._current) from e
        return new

    def _retire(self, old: str) -> None:
        """Remove only the projection we just replaced. Preserve other objects and dependants."""
        if not _SCHEMA.fullmatch(old):
            raise RebuildFailed("Invalid previous projection schema")
        try:
            with self.conn.transaction(), self.conn.cursor() as c:
                c.execute(f'DROP TABLE "{old}".assertions, "{old}".connections, "{old}".items RESTRICT')
                c.execute(f'DROP FUNCTION "{old}".identifier_entries(jsonb), "{old}".discovery_entries(jsonb), '
                          f'"{old}".target_entries(jsonb), "{old}".extension_content(jsonb) RESTRICT')
                c.execute(f'DROP SCHEMA "{old}" RESTRICT')
        except DependentObjectsStillExist:
            # An external view or additional object would be lost by CASCADE.
            self.ledger.log("tend", "projection_retained", "additional objects or dependencies", schema=old)

    def _replay(self) -> None:
        skip = self.quarantined()
        events: list[tuple] = []
        for kind, records, key in ((0, self.ledger.messages(), "sent_at"), (1, self.ledger.owner_acts(), "at")):
            for record in records:
                if record["id"] in skip:
                    continue
                self._current = record["id"]  # even the timestamp may fail the current grammar
                events.append((instants.sort_key(record[key]), kind, record["id"], record))
        self._current = None
        for _, kind, rid, x in sorted(events, key=lambda e: e[:3]):
            self._current = rid
            if kind == 0:
                self.project_message(x["id"])
                self.ledger.set_meta("latest_sent_at", x["sent_at"])
            else:
                self.project_owner_act(x)
        self._current = None
