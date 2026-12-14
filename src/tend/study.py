"""Read-only coordination tasks. A personal expectation is never a native statement."""

from __future__ import annotations

from dataclasses import dataclass
from time import time_ns

from attedra_ref import chain_history
from attedra_ref.agent_drafts import ReviewInbox
from attedra_ref.agent_protocol import public
from attedra_ref.design import Design, Quad
from attedra_ref.errors import WriteError
from attedra_ref.guided import GuidedEngine

from . import ids, instants
from .brief import connection_act, describe_connections
from .questions import TendAgent

NS = 1_000_000_000


def tick(text: str, *, cutoff=False) -> int:
    """This application resolves native ticks to Unix nanoseconds, preserving ties."""
    if text == "now" and cutoff:
        return time_ns()
    i = instants.interval(text)
    start, end = i.start * NS, i.end * NS
    if start.denominator != 1 or end.denominator != 1:
        raise ValueError("The coordination clock supports at most nine fractional digits")
    return int(end) - 1 if cutoff else int(start)


@dataclass
class Statement:
    at: int
    recipients: list[str]
    values: dict

    def submit(self, account, project, ref):
        # The membership witness is Tend's, distinct from the sender's issuance.
        register = "tend:membership"
        account.issue(Quad(ref.source, ref.context, ref.source, None), self.at, self.recipients)
        account.issue(Quad(register, ref.context, register, None), self.at, self.recipients)
        account.connection(Quad(ref.item, ref.context, register, None), self.at, project, ref.item)
        account.state(ref, self.at, self.values)


def statements(app, track=None):
    """Group as Projector.project_message does. Only submitted values can be grounds.

    Corrections follow the current identity map. A doubtful reading is visible in
    the brief but cannot capture a project duty. Surface the omission on every read.
    """
    roots = app.ledger.roots()
    wanted = None if track is None else {roots.get(x, x) for x in track}
    skip = app.projector.quarantined()
    records, notices, labels = {}, [], {}
    if track:
        # A merge changes the ledger's current reading. Keep the old address
        # visible in the review, without silently retargeting a frozen decision.
        for old in sorted(track):
            if roots.get(old, old) != old:
                labels[old] = f"{old} (now {roots[old]})"
    for c, m in app.ledger.message_claims():
        if c.kind != "statement":
            continue
        item = roots.get(c.subject_id, c.subject_id)
        if wanted is not None and item not in wanted:
            continue
        if c.message_id in skip:
            notices.append(f"Statement {c.id} is set aside. Check the morning list.")
            continue
        if "low_confidence" in (c.flags or []):
            notices.append(f"Best reading {c.id} excluded from project evidence.")
            continue
        ref = Quad(item, ids.event(m["provider"], m["provider_id"]), m["stream_id"], None)
        if ref not in records:
            audience = sorted({app.cfg.owner_for(p) for p in m["recipients"]})
            records[ref] = Statement(tick(m["sent_at"]), audience, {})
        records[ref].values[c.property] = c.value
        if item not in labels:
            labels[item] = (app.ledger.item(item) or {}).get("label") or item
    return records, labels, notices


@dataclass
class Study:
    design: Design
    project: str
    at: int
    labels: dict
    notices: list[str]

    @classmethod
    def personal(cls, app, cutoff):
        records, labels, notices = statements(app)
        design = Design(maintain=False)
        for ref, row in records.items():
            row.submit(design, ids.SCOPE, ref)
        return cls(design, ids.SCOPE, tick(cutoff, cutoff=True), labels, notices)

    def agent(self, *, participant=None, guided=False, **options):
        """One detached task per local owner. The participant is an evidence filter."""
        if guided:
            if "engine" in options:
                raise ValueError("Choose either guided traversal or a custom engine")
            options["engine"] = GuidedEngine
        return TendAgent(
            self.design,
            project=self.project,
            at=self.at,
            labels=self.labels,
            perspective=participant or "record",
            **options,
        )

    def ask(self, question, *, participant=None, inbox=None, request_key=None, guided=False):
        if bool(inbox) != bool(request_key):
            raise ValueError("Supply both an inbox and a request key")
        agent = self.agent(participant=participant, guided=guided)
        result = agent.ask(question)
        describe_connections(result, self.labels)
        if inbox:
            data = result.get("data", {})
            review = data.get("review") or data.get("simulation", {}).get("review")
            if not review or participant or self.notices:
                raise WriteError("no_reviewable_package")
            result["receipt"] = ReviewInbox(inbox).handoff(
                agent, request_key, review["handle"], review["digest"]
            )
        if self.notices:
            result["complete"] = False
        return dict(result, project=self.project, notices=self.notices)

    def report(self, mode="base", *, option=None, members=(), participant=None, **filters):
        report = chain_history.report(
            self.design,
            self.project,
            self.at,
            mode,
            option=option,
            members=members,
            participant=participant,
            **filters,
        )
        return public(dict(report, notices=self.notices, complete=report["complete"] and not self.notices))

    def compare(self, before, after, **filters):
        """Preserve exact losses of applicability alongside apparent clearings."""
        if filters.get("participant") is not None:
            raise WriteError("use_participant_reports")
        chains = chain_history.compare(self.design, self.project, self.at, before, after, **filters)
        direct = self.design.compare_designs(
            self.at, dict(before, project=self.project), dict(after, project=self.project)
        )
        if filters.get("items"):
            direct = {f: v for f, v in direct.items() if f.item in filters["items"]}
        if filters.get("property"):
            direct = {f: v for f, v in direct.items() if f.prop == filters["property"]}
        return public(dict(chains=chains, direct=direct, notices=self.notices))

    def work(self):
        """List each live expectation once, keeping every directive's own duty number."""
        account = self.design.governing(self.at, self.project)
        rows = {}
        for ref, decision in account["directives"].items():
            option = self.design.exact(ref).data.line
            for number, (need, status, evidence) in enumerate(decision["duties"], 1):
                unit = need.expectation
                if ref not in account["duties"].get(unit, ()):
                    continue
                field = need.field
                # Retain the original single-directive fields for existing clients.
                if unit not in rows:
                    rows[unit] = dict(
                        expectation=unit, directive=ref, option=option, number=number,
                        field=field, proposed=need.proposed, status=status, evidence=set(),
                        supports=account["duties"][unit], supporting_decisions=[],
                        citations=[], label=self.labels.get(field.item, field.item),
                    )
                    if field.edge:
                        rows[unit]["act"] = connection_act(field.item, field.source, need.proposed.value)
                row = rows[unit]
                row["supporting_decisions"].append(
                    dict(directive=ref, option=option, number=number, status=status,
                         proposed=need.proposed, evidence=evidence)
                )
                if status == "ambiguous":
                    row["status"] = status
                row["evidence"].update(evidence)
                row["citations"].extend([ref, *sorted(need.proposed.origins, key=repr)])
        for row in rows.values():
            row["citations"] = list(dict.fromkeys(row["citations"]))
        issued = chain_history.report(self.design, self.project, self.at)
        findings = issued["findings"]
        summaries = [
            {
                "label": self.labels.get(f["item"], f["item"]),
                "property": f["property"],
                "sources": [s["end"]["source"] for s in f["sides"]],
                "citations": f["basis"],
            }
            for f in findings[:5]
        ]
        notices = self.notices.copy()
        if not issued["complete"] or issued["ambiguous"] or issued["gaps"]:
            notices.append(
                "Some comparisons have gaps, limits or multiple outcomes. Check the project report."
            )
        return public(
            dict(
                project=self.project,
                design={"mode": "governing"},
                duties=list(rows.values()),
                notices=notices,
                findings=summaries,
                total_findings=len(findings),
                conflicts=account["conflicts"],
                combinations_due=account["combinations_due"],
            )
        )
