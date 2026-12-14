"""Optional trusted host for PostgreSQL proposals. No model tool imports this.

Use a dedicated NativeSession and a trusted, local authorization callback.
Installation and principal authentication are responsibilities of the host.
"""
from __future__ import annotations

from .agent_protocol import PROFILE, digest, ensure, public, selector
from .chains import compare_chains, validate_values
from .design import Quad
from .values import parse_json_text, to_json_text


class ProposalHost:
    """Serialize decisions, proposal statements, history and receipts together.

    A principal is supplied by the authenticated application. The callback
    accepts (principal, operation, project) and must return the boolean True.
    It must be local, synchronous and bound to the same grant lifecycle.
    """
    def __init__(self, session, principal, authorize, *, schema):
        ensure(isinstance(principal, str) and principal and callable(authorize))
        from psycopg import sql
        self.session, self.principal, self.authorize = session, principal, authorize
        ensure(isinstance(schema, str) and schema)
        self._table = sql.Identifier(schema, "attedra_proposal_decisions")
        self._schema = schema

    def _execute(self, statement, params=()):
        from psycopg import sql
        query = sql.SQL(statement).format(table=self._table)
        return self.session.conn.execute(query, params)

    def _allow(self, op, project):
        ensure(self.authorize(self.principal, op, project) is True, "unavailable")

    def install(self):
        """Create the host ledger only in a separate, pre-existing application schema."""
        self._allow("install", None)
        with self.session.conn.transaction():
            ensure(self.session.conn.execute("SELECT current_schema()").fetchone()[0] != self._schema,
                   "unsupported")
            self._execute("""
                CREATE TABLE IF NOT EXISTS {table} (
                    principal text NOT NULL, project text NOT NULL, request_key text NOT NULL,
                    checksum text NOT NULL, package text NOT NULL,
                    state text NOT NULL CHECK (state IN ('approved','rejected','issued')),
                    expires timestamptz NOT NULL, receipt text,
                    PRIMARY KEY (principal, project, request_key),
                    CHECK ((state='issued') = (receipt IS NOT NULL))
                )""")
            # An earlier ledger has no evidence of the approving task. Its
            # receipts remain readable but pending approvals cannot be reused.
            self._execute("ALTER TABLE {table} ADD COLUMN IF NOT EXISTS approval_scope text")

    def _approval_scope(self, agent):
        # Locking the native writer first pins this relation set throughout
        # the decision. Identical project bytes in another store do not grant
        # authority there. The task's grant tracks external generation changes.
        store = self.session.conn.execute("""
            SELECT current_database(), 'items'::regclass::oid,
                   'connections'::regclass::oid, 'assertions'::regclass::oid
        """).fetchone()
        return digest([agent._snapshot, store])

    def _key(self, project, request):
        ensure(isinstance(request, str) and 0 < len(request) <= 128)
        return self.principal, project, request

    def _read(self, key, expected):
        row = self._execute("""
            SELECT checksum,state,receipt,expires>clock_timestamp(),package,approval_scope
              FROM {table}
             WHERE principal=%s AND project=%s AND request_key=%s FOR UPDATE
        """, key).fetchone()
        if row:
            ensure(row[0] == expected, "stale_basis")
        return row

    def decide(self, agent, request, handle, expected, *, approve):
        """Persist one explicit human approval or rejection of these exact bytes."""
        ensure(type(approve) is bool)
        project = agent.project
        key = self._key(project, request)
        self._allow("approve" if approve else "reject", project)
        with self.session.batch():
            self._allow("approve" if approve else "reject", project)
            package = agent.review(handle, expected)
            # An existing-option recommendation is never an authorization
            # to issue that sheet, adopt a design or replace a target.
            ensure(package["kind"] in ("value", "link", "rule"), "unsupported")
            ensure(package["revision"] == digest(self.session.snapshot()._events), "stale_basis")
            row = self._read(key, expected)
            scope = self._approval_scope(agent)
            agent._check()
            state = "approved" if approve else "rejected"
            if row:
                if row[1] == state:
                    ensure(not approve or (row[3] and row[5] == scope), "expired_snapshot")
                    return state
                ensure(row[1] == "approved" and not approve, "unavailable")
                self._execute("""
                    UPDATE {table} SET state='rejected'
                    WHERE principal=%s AND project=%s AND request_key=%s
                """, key)
            else:
                remaining = agent._expiry - agent._clock()
                ensure(remaining > 0, "expired_snapshot")
                self._execute("""
                    INSERT INTO {table}
                     (principal,project,request_key,checksum,package,state,expires,approval_scope)
                     VALUES (%s,%s,%s,%s,%s,%s,clock_timestamp()+%s*interval '1 second',%s)
                """, (*key, expected, to_json_text(package), state, min(900, remaining), scope))
            self._allow("approve" if approve else "reject", project)
            agent._check()
        return state

    def receipt(self, project, request, expected):
        self._allow("receipt", project)
        with self.session.conn.transaction():
            row = self._read(self._key(project, request), expected)
            self._allow("receipt", project)
            return row[2] if row else None

    def issue(self, agent, request, handle, expected):
        """Consume an approval once. Initial operation needs a live matching task."""
        project = agent.project
        key = self._key(project, request)
        self._allow("issue", project)
        with self.session.conn.transaction():
            with self.session.batch():
                row = self._read(key, expected)
                self._allow("issue", project)
                ensure(row and row[1] != "rejected", "unavailable")
                if row[1] == "issued":
                    return row[2]
                ensure(row[3] and row[5] == self._approval_scope(agent), "expired_snapshot")
                package = agent.review(handle, expected)
                ensure(package["profile"] == PROFILE and package["kind"] in ("value", "link", "rule")
                       and to_json_text(package) == row[4], "stale_basis")
                account = self.session.snapshot()
                ensure(package["revision"] == digest(account._events), "stale_basis")
                draft = package["proposal"]
                proposal = selector(draft["proposal"])
                ref = proposal.ref
                frame = package["frame"]
                t = frame["cutoff"]
                ensure(ref.source == agent._proposal_source and ref.option == agent._proposal_option
                       and proposal.prop and frame["perspective"] == "record"
                       and agent._scopes is None and agent.scope == project
                       and frame["design"]["mode"] == "base" and not agent._interpretation,
                       "unsupported")
                # This host only issues against the latest complete record.
                ensure(all(e.at <= t for e in account._events.values()), "stale_basis")
                before = self.session.chain_report(project, t)
                self.session.issue(Quad(ref.source, ref.context, ref.source, None), t)
                self.session.declare(Quad(ref.option, ref.context, ref.source, None), t,
                                     project, ref.option + "-set")
                value = parse_json_text(draft["value_json"])
                self.session.state(ref, t, validate_values({proposal.prop: value}))
                after = self.session.chain_report(project, t, mode="preview", members=[ref.option])
                # The application-level frame encodings differ in explicit
                # defaults. Validate every computed fact, including support.
                def facts(r):
                    return public({k: v for k, v in r.items() if k != "frame"})
                ensure(facts(before) == facts(package["before"]) and
                       facts(after) == facts(package["submitted"]), "stale_basis")
                ensure(compare_chains(before, after)["complete"], "stale_basis")
                receipt = digest([key, expected, proposal])
                self._allow("issue", project)
                agent._check()
                updated = self._execute("""
                    UPDATE {table} SET state='issued', receipt=%s
                     WHERE principal=%s AND project=%s AND request_key=%s
                       AND state='approved' AND expires>clock_timestamp() AND approval_scope=%s
                """, (receipt, *key, row[5]))
                ensure(updated.rowcount == 1, "expired_snapshot")
            # _flush and history maintenance ran inside the same transaction.
            agent._check()
            self._allow("issue", project)
        return receipt
