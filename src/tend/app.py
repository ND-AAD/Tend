"""Wiring: one connection, the ledger, the projection, and the owner's acts."""
from __future__ import annotations

import psycopg

from . import brief, ids, instants, projects
from .config import Config
from .ingest_mail import MailIngest
from .ledger import Ledger
from .projector import Projector, RebuildFailed
from .study import Study


class App:
    def __init__(self, cfg: Config, conn=None) -> None:
        self.cfg = cfg
        self.conn = conn or psycopg.connect(cfg.database_url, autocommit=True)
        try:
            self.ledger = Ledger(self.conn)
            self.ledger.install()
            self.projector = Projector(self.conn, self.ledger, cfg)
            with self.projector.exclusive():
                self.projector.initialise()
                if self.ledger.unprojected():
                    self.projector.refresh("startup")
        except BaseException:
            if conn is None:
                self.conn.close()
            raise

    @property
    def session(self):
        return self.projector.session

    def mail(self, extractor, resolver) -> MailIngest:
        return MailIngest(self.cfg, self.ledger, self.projector, extractor, resolver)

    def brief(self, cutoff: str = "now") -> brief.Brief:
        with self.projector.exclusive():       # a rebuild by another command cannot swap mid-read
            return self._brief(cutoff)

    def _brief(self, cutoff: str) -> brief.Brief:
        """The morning list. Pending corrections, merges and out-of-order arrivals are applied by
        one rebuild first, so the list never shows a reading the assistant has already revised.
        If that rebuild fails the list is still served, from the previous projection, and says so."""
        warning = None
        try:
            self.projector.refresh()
        except RebuildFailed as e:
            warning = f"this list may be out of date: the store could not be rebuilt ({str(e)[:120]})"
        skip = self.projector.quarantined()
        b = brief.build(self.session, self.ledger, self.cfg, cutoff, skip=skip)
        if warning:
            b.notices.insert(0, warning)
        for rid in skip:
            m = self.ledger.message(rid)
            who = f"a message from {m['producer_id'].split(':', 1)[-1]} on {m['sent_at'][:10]}" if m else f"record {rid}"
            b.notices.append(f"{who} could not be recorded and is set aside; nothing from it is on this list")
        for project in self.projects():
            if warning:
                b.notices.append(f"{project} project work unavailable while the ledger is stale")
                continue
            try:
                work = self.study(project, b.cutoff).work()
            except Exception as exc:  # noqa: BLE001
                # A damaged or unsupported native account cannot silence personal requests.
                if getattr(exc, "code", None) == "project_upgrade_required":
                    b.notices.append(f"{project} project work unavailable. {exc}")
                else:
                    b.notices.append(f"Could not check {project} project work ({type(exc).__name__}). Run audit.")
            else:
                b.projects.append(work)
                b.notices.extend(f"{project} • {n}" for n in work["notices"])
        return b

    def projects(self) -> list[str]:
        return [r[0] for r in self.ledger._q("SELECT id FROM ledger.projects ORDER BY id")]

    def study(self, project: str | None = None, cutoff: str = "now") -> Study:
        if project is None:
            with self.projector.exclusive():
                self.projector.refresh()
                return Study.personal(self, cutoff)
        with projects.account(self, project) as (session, settings):
            return projects.snapshot(self, project, session, settings, cutoff)

    def ask(self, question: str, *, project=None, cutoff="now", **options) -> dict:
        """Use the personal expectation engine for the owner's list. Keep native work distinct."""
        with self.projector.exclusive():
            personal = {
                "brief": (), "what remains": (), "what do i need to do": (), "what's on my list": (),
                "what is overdue": ("Overdue",), "what's overdue": ("Overdue",),
                "what am i waiting on": ("Waiting on others",),
                "what do i owe": ("Overdue", "Your commitments"),
            }
            key = question.lower().strip(" ?.")
            if not project and key in personal:
                options.pop("guided", None)  # Personal commitments always use the base Session.
                if any(options.values()):
                    raise ValueError("The morning list is an owner-only read")
                b = self.brief(cutoff)
                sections = personal[key]
                if sections:
                    b.lines = [line for line in b.lines if line.section in (*sections, "Needs review")]
                    b.projects = []
                    answer = "\n".join([*b.notices, *(line.text for line in b.lines)])
                    if not b.lines:
                        answer = (answer + "\nNo matching commitments shown.").strip()
                else:
                    answer = b.render()
                return {"intent": "brief", "answer": answer, "data": b.as_dict()}
            result = self.study(project, cutoff).ask(question, **options)
            if result.get("intent") == "work" and not project:
                result["answer"] = "Use tend brief for personal commitments. " + result["answer"]
            return result

    def owner_act(self, kind: str, claim_id: str, at: str, until: str | None = None,
                  note: str | None = None) -> str:
        """Your snooze or withdraw of an expectation (SPEC §8.3). Targets the claim, not the
        Assertion, so it survives a rebuild that rewrites the claim (deviation D3)."""
        if kind not in ("snooze", "withdraw"):
            raise ValueError(kind)
        instants.interval(at)
        if until is not None:
            instants.interval(until)
        act_id = "oa-" + ids._h(kind, claim_id, at)
        with self.projector.exclusive():
            # recorded with its unprojected marker in one transaction: a kill before the
            # projection completes is repaired by the next command (Z4, §8.2)
            with self.conn.transaction():
                self.ledger.add_owner_act(act_id, kind, {"claim": claim_id}, at, until, note)
                self.ledger._q("INSERT INTO ledger.unprojected VALUES (%s) ON CONFLICT DO NOTHING", (act_id,))
            self.projector.project_owner_act(self.ledger.owner_acts_by_id(act_id))
            self.ledger.mark_projected(act_id)
        return act_id

    def close(self) -> None:
        self.conn.close()
