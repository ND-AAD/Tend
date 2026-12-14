"""The morning list (SPEC §10): Attedra's what-remains read, grouped and grounded.

Every line carries the exact references it relies on. A line whose references do not resolve
through the `exact` read is omitted and logged; the list never shows a claim the store lacks.

Nothing Tend read is hidden: besides what remains, the list shows requests closed only on a best
reading, requests the audit could not place, and messages the store had to set aside."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from attedra_ref import adapter
from attedra_ref.values import to_json_text

from . import ids, instants, schema, wire
from .config import Config
from .ledger import Ledger


def connection_act(start: str, end: str, active: bool) -> dict:
    """An edge field encodes the ordered pair, not the issuing document."""
    return {
        "kind": "connect" if active else "disconnect",
        "connection": {"@ref": "connection", "from": start, "to": end},
    }


def _duty_text(duty: dict, label: str) -> str:
    if "act" in duty:
        act = duty["act"]
        pair = act["connection"]
        return f"{act['kind'].capitalize()} {pair['from']} → {pair['to']}"
    field = duty["field"]
    proposed = duty["proposed"]
    value = proposed["value"] if proposed["state"] == "stated" else proposed["state"]
    words = value if isinstance(value, str) else to_json_text(value)
    return f"{label} • {field['prop'] or 'whole item'} → {words} from {field['source']}"


def describe_connections(result: dict, labels=None) -> None:
    """Render mixed decision answers using only the agent's visible results."""
    if result.get("intent") != "work":
        return
    data = result["data"]
    decisions = data.get("decisions", [])
    if not any(d["field"]["edge"] for dec in decisions for d in dec["duties"]):
        return
    labels = labels or {}
    lines = []
    for dec in decisions:
        name = labels.get(dec["option"], dec["option"])
        lines.append(f"{name} [{dec['directive']['context']}] is {dec['standing']}.")
        for duty in dec["duties"]:
            field = duty["field"]
            if field["edge"]:
                duty["act"] = connection_act(field["item"], field["source"], duty["proposed"]["value"])
            text = _duty_text(duty, labels.get(field["item"], field["item"]))
            evidence = ", ".join(ref["context"] for ref in duty["evidence"])
            lines.append(f"{text} — {duty['status']}" + (f" [{evidence}]" if evidence else "") + ".")
    for request in data.get("requests", []):
        ref = request["request"]
        lines.append(f"{ref['source']} · {ref['item']} · {request['property']} — {request['answer']['state']}.")
    result["answer"] = " ".join(lines)


@dataclass
class Line:
    section: str
    text: str
    refs: list[str]
    claim_id: str

    @property
    def citations(self) -> list[dict]:
        return [wire.base_ref(ref) for ref in self.refs]


@dataclass
class Brief:
    cutoff: str
    lines: list[Line] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    changed: set[str] = field(default_factory=set)      # claims a rewrite ended or moved, as shown

    projects: list[dict] = field(default_factory=list)

    def section(self, name: str) -> list[Line]:
        return [l for l in self.lines if l.section == name]

    def as_dict(self) -> dict:
        """Use exact, design-qualified references at the JSON boundary."""
        return {
            "wire_version": adapter.NATIVE, "origin_format": adapter.LEGACY,
            "design": {"mode": "base"}, "cutoff": self.cutoff,
            "lines": [{"section": line.section, "text": line.text, "claim_id": line.claim_id,
                       "citations": line.citations} for line in self.lines],
            "projects": self.projects,
            "notices": list(self.notices), "changed": sorted(self.changed),
        }

    def render(self) -> str:
        out = [f"Morning list, as of {self.cutoff}"]
        out += [f"Note: {n}" for n in self.notices]
        if not any(l.section in OPEN_SECTIONS or l.section == "Needs review" for l in self.lines):
            if self.projects or self.notices:
                out.append("\nNo open personal commitments shown.")
            else:
                out.append("\nNothing open.")
        for name in SECTIONS:
            ls = self.section(name)
            if ls:
                out.append(f"\n{name}")
                out += [f"- {l.text}" for l in ls]
        for project in self.projects:
            rows = []
            for duty in project["duties"]:
                decisions = ", ".join(
                    f"{d['option']} #{d['number']}" for d in duty["supporting_decisions"]
                )
                rows.append(f"- {_duty_text(duty, duty['label'])} ({duty['status']}, {decisions})")
            if project["conflicts"]:
                rows.append("- Conflicting requirements need review.")
            if project["combinations_due"]:
                rows.append("- Check the combined effect of accepted options.")
            if rows:
                out.append(f"\nProject decisions • {project['project']}")
                out.extend(rows)
            if project["findings"]:
                out.append(f"\nIssued disagreements • {project['project']}")
                for entry in project["findings"]:
                    sources = " and ".join(entry["sources"])
                    out.append(f"- {entry['label']} • {entry['property']} differs between {sources}")
                if project["total_findings"] > len(project["findings"]):
                    out.append(f"Showing five of {project['total_findings']}. Use tend report for all findings.")
        return "\n".join(out)


# Quiet rule: a line is marked "untouched for N days" when no recorded message has touched its
# subject for QUIET_DAYS: a message carrying a claim about it, or any message in a thread linked to
# it (a review, a push, a reply that maps to no claim). Derived at read time, never a deadline.
QUIET_RULE = "quiet-v2"
QUIET_DAYS = 7
# Requests closed on a best reading, and requests the audit refused, are shown for this long.
RECENT_RULE = "recent-v1"
RECENT_DAYS = 14


def activity(ledger: Ledger, skip=frozenset()) -> dict[str, list[str]]:
    """Each Item root with the instants of the messages that touched it, read once per list."""
    by_thread: dict[str, set[str]] = {}
    for f, t, _ in ledger.all_links():
        if f.startswith("thread:"):
            by_thread.setdefault(f, set()).add(ledger.root(t))
    out: dict[str, list[str]] = {}
    for m in ledger.messages():
        if m["id"] in skip:
            continue
        for r in by_thread.get(m["thread_id"] or "", ()):
            out.setdefault(r, []).append(m["sent_at"])
    for c, m in ledger.message_claims():
        if m["id"] not in skip:
            out.setdefault(ledger.root(c.subject_id), []).append(m["sent_at"])
    return out


def last_activity(ledger: Ledger, subject: str, cutoff: str, act: dict | None = None) -> str | None:
    """The latest instant, not after the cutoff, of a message that touched the subject."""
    act = activity(ledger) if act is None else act
    end = instants.interval(cutoff).end
    times = [t for t in act.get(ledger.root(subject), []) if instants.interval(t).start < end]
    return max(times, key=instants.sort_key) if times else None


def quiet_days(ledger: Ledger, subject: str, cutoff: str, act: dict | None = None) -> int | None:
    last = last_activity(ledger, subject, cutoff, act)
    if last is None:
        return None
    days = (instants.interval(cutoff).start - instants.interval(last).start) // 86400
    return days if days >= QUIET_DAYS else None


OPEN_SECTIONS = ("Overdue", "Your commitments", "Waiting on others", "Coming up")
SECTIONS = OPEN_SECTIONS + ("Needs review", "Changed by my re-checks", "Closed on my best reading", "Could not place")


def _label(ledger: Ledger, item_id: str) -> str:
    it = ledger.item(item_id)
    return (it and it["label"]) or item_id


def _kind(ledger: Ledger, item_id: str) -> str:
    it = ledger.item(ledger.root(item_id))
    return it["kind"] if it else ""


def _person(ledger: Ledger, pid: str | None, cfg: Config) -> str:
    if not pid:
        return "someone"
    if pid == cfg.owner_id:
        return "you"
    return pid.split(":", 1)[-1]


def build(session, ledger: Ledger, cfg: Config, cutoff: str = "now", *, skip=frozenset()) -> Brief:
    if cutoff != "now":
        instants.interval(cutoff)
    r = session.read("what_remains", {"frame": {"scope": ids.SCOPE, "cutoff": cutoff},
                                      "attention_filter": "ignore"})
    brief = Brief(cutoff=r["frame"]["cutoff"])
    owner_elig = ids.elig(cfg.owner_id)
    act = activity(ledger, skip)
    deadline_words = {(x["detail"].get("message"), x["detail"].get("ordinal")): x["detail"].get("text")
                      for x in ledger.revisions("deadline_refused")}
    entries = ((group, e) for group in ("open", "upcoming", "ambiguous", "limitations") for e in r[group])
    for group, e in entries:
        if e["kind"] != "expectation":
            continue
        unit = e["unit"]
        ref = wire.base_ref(unit)
        subject, source, prop = ref["item"], ref["source"], ref["property"]
        claim_id = ref["context"].removeprefix("expctx:")
        c = ledger.claim(claim_id)
        if c is None:
            ledger.log("brief", "ungrounded_line", "no ledger claim for unit", unit=unit)
            brief.notices.append("A personal request has no ledger claim. Run tend audit.")
            continue
        began = e.get("began") or {}
        basis = began.get("record", began.get("records", []))
        refs = [unit, *([basis] if isinstance(basis, str) else basis)]
        if not _grounded(session, ledger, refs, unit):
            brief.notices.append(f"Request {claim_id} could not be verified. Run tend audit.")
            continue
        standing = e.get("standing", {})
        what = schema.task(_kind(ledger, subject), prop, c.value, c.form)
        label = _label(ledger, subject)
        text = f"{what[0].upper()}{what[1:]}: {label}" if what in schema.TASKS.values() else f"{label} ({what})"
        if c.deadline:
            text += f", due {c.deadline}"
        elif "deadline_unchecked" in (c.flags or []):
            words = deadline_words.get((c.message_id, c.ordinal))
            text += f', they said "{words}" (date not checked)' if words else ", date not checked"
        if source == owner_elig:
            text += f", asked by {_person(ledger, c.party_id, cfg)}" if c.party_id != cfg.owner_id else ""
        else:
            text += f", owed by {_person(ledger, c.obligated_id, cfg)}"
        quiet = quiet_days(ledger, subject, brief.cutoff, act)
        if quiet is not None:
            text += f", untouched for {quiet} days"
        if "low_confidence" in (c.flags or []):
            text += " (my best reading)"
        if group == "limitations":
            section = "Needs review"
            text += f" (standing unavailable, {e['limitation']})"
        elif group == "ambiguous":
            section = "Needs review"
            text += (" (snooze timing uncertain)" if standing.get("attention") == "ambiguous"
                     else " (standing uncertain)")
        elif group == "upcoming":
            section = "Coming up"
        elif source != owner_elig:
            section = "Waiting on others"
        elif standing.get("overdue"):
            section = "Overdue"
        else:
            section = "Your commitments"
        brief.lines.append(Line(section, text, refs, claim_id))
    open_ids = {l.claim_id for l in brief.lines}
    _closed_on_best_reading(session, ledger, cfg, brief, open_ids, skip)
    _changed_by_rewrite(session, ledger, cfg, brief)
    _could_not_place(session, ledger, brief, skip)
    brief.lines.sort(key=lambda l: (SECTIONS.index(l.section),
                                    0 if (ledger.claim(l.claim_id) and ledger.claim(l.claim_id).form == "ask") else 1,
                                    l.text))
    return brief


def _recent(at: str, cutoff: str) -> bool:
    age = instants.interval(cutoff).end - instants.interval(at).start
    return 0 < age < RECENT_DAYS * 86400


def _grounded(session, ledger: Ledger, refs: list[str], what: str) -> bool:
    if all(wire.resolve(session, wire.base_ref(ref)) is not None for ref in refs):
        return True
    ledger.log("brief", "ungrounded_line", "reference did not resolve", line=what, refs=refs)
    return False


def _closed_on_best_reading(session, ledger: Ledger, cfg: Config, brief: Brief, open_ids: set[str],
                            skip=frozenset()) -> None:
    """Show a guess only when it is the actual qualifying evidence at this cutoff.

    Find candidates by subject and property, then ask Attedra for fulfillment.
    A snooze, withdrawal or matching statement by an ineligible sender is insufficient.
    """
    roots = ledger.roots()
    pairs = [(c, m) for c, m in ledger.message_claims() if m["id"] not in skip]
    guesses = {}
    for s, m in pairs:
        if s.kind == "statement" and "low_confidence" in (s.flags or []) and _recent(m["sent_at"], brief.cutoff):
            subject = roots.get(s.subject_id, s.subject_id)
            ref = f"{subject}|{ids.event(m['provider'], m['provider_id'])}|{m['stream_id']}"
            guesses.setdefault((subject, s.property), {})[ref] = (s, m)
    if not guesses:
        return

    for c, _ in pairs:
        if c.kind != "commitment" or c.id in open_ids:
            continue
        subject = roots.get(c.subject_id, c.subject_id)
        candidates = guesses.get((subject, c.property))
        if not candidates:
            continue
        expectation = f"{subject}|{ids.expctx(c.id)}|{ids.elig(cfg.owner_for(c.obligated_id))}"
        result = session.read("expectation", {"ref": expectation, "frame": {"cutoff": brief.cutoff}})
        standing = result.get("properties", {}).get(c.property, {})
        if standing.get("standing") != "fulfilled":
            continue
        evidence = standing["fulfilled_by"]
        refs = [evidence] if isinstance(evidence, str) else evidence
        if not refs or not all(ref in candidates for ref in refs):
            continue
        s, sm = candidates[refs[0]]
        refs = [f"{ref}#{c.property}" for ref in [expectation, *refs]]
        what = schema.task(_kind(ledger, subject), c.property, c.value, c.form)
        text = (f'{what[0].upper()}{what[1:]}: {_label(ledger, subject)}, closed by "{s.quote}" from '
                f"{_person(ledger, sm['producer_id'], cfg)} (my best reading)")
        if _grounded(session, ledger, refs, text):
            brief.lines.append(Line("Closed on my best reading", text, refs, c.id))


def _changed_by_rewrite(session, ledger: Ledger, cfg: Config, brief: Brief) -> None:
    """SPEC §8.2: every open request a rewrite (re-check, correction, merge, set-aside record)
    ended or moved, with what changed and why. Shown for RECENT_DAYS from the rewrite."""
    now = datetime.now(UTC)
    latest: dict[str, dict] = {}
    for r in ledger.revisions("obligation_changed"):
        if (now - r["at"]).days < RECENT_DAYS:
            latest[r["detail"]["claim"]] = r
    for cid, r in latest.items():
        d = r["detail"]
        c = ledger.claim(d.get("now_claim") or cid) or ledger.claim(cid)
        m = c and ledger.message(c.message_id)
        if not m:
            continue
        was = ledger.root(d["was_subject"])
        what = schema.task(_kind(ledger, was), c.property, c.value, c.form)
        who = f", asked by {_person(ledger, c.party_id, cfg)}" if c.party_id and c.party_id != cfg.owner_id else ""
        if d["change"] == "moved":
            ended = ", no longer open" if d.get("ended") else ""
            text = (f"{what[0].upper()}{what[1:]}: {_label(ledger, ledger.root(d['now_subject']))} "
                    f"(was {_label(ledger, was)}){who}{ended}; {r['reason']}")
        else:
            text = f"{what[0].upper()}{what[1:]}: {_label(ledger, was)}{who}, no longer open; {r['reason']}"
        refs = [f"{m['stream_id']}|{ids.event(m['provider'], m['provider_id'])}|{m['stream_id']}"]
        if wire.resolve(session, wire.base_ref(refs[0])) is not None:
            brief.lines.append(Line("Changed by my re-checks", text, refs, c.id))
        else:
            # its message is not in the store (set aside): it cannot be grounded, so it is a note
            brief.notices.append(text)
        brief.changed.add(c.id)


def _could_not_place(session, ledger: Ledger, brief: Brief, skip=frozenset()) -> None:
    """Requests the audit refused (SPEC §6.3), with the sender's own words, and messages the store
    had to set aside (SPEC §8.2). Refused statements are counted, not listed."""
    seen, statements = set(), 0
    for r in ledger.revisions("audit_refused"):
        d = r["detail"]
        key = (d.get("message"), d.get("ordinal"))
        if key[0] in skip or key in seen or not d.get("sent_at") or not _recent(d["sent_at"], brief.cutoff):
            continue
        seen.add(key)
        if d.get("code") == "quote_not_in_body":
            # the words are the extractor's, not the sender's: name the message, not the words
            if d.get("claim_kind") == "commitment":
                m = ledger.message(d["message"])
                if m:
                    refs = [f"{m['stream_id']}|{ids.event(m['provider'], m['provider_id'])}|{m['stream_id']}"]
                    text = (f"A request from {m['producer_id'].split(':', 1)[-1]}, {m['sent_at'][:10]}, that I could "
                            "not read reliably (the words I extracted are not in the message)")
                    if _grounded(session, ledger, refs, text):
                        brief.lines.append(Line("Could not place", text, refs, ""))
            else:
                statements += 1
            continue
        if d.get("claim_kind") != "commitment":
            statements += 1
            continue
        m = ledger.message(d["message"])
        if not m:
            continue
        refs = [f"{m['stream_id']}|{ids.event(m['provider'], m['provider_id'])}|{m['stream_id']}"]
        sender = m["producer_id"].split(":", 1)[-1]
        why = {"property_outside_schema": "I have no word for what was asked",
               "person_not_in_message": "the person it names is not on the message"}.get(d["code"], d["code"])
        text = f"\"{d.get('quote')}\" from {sender}, {m['sent_at'][:10]} ({why})"
        if _grounded(session, ledger, refs, text):
            brief.lines.append(Line("Could not place", text, refs, ""))
    if statements:
        brief.notices.append(f"{statements} statement{'s' if statements > 1 else ''} in recent mail could not be "
                             "placed and changed nothing on this list")
