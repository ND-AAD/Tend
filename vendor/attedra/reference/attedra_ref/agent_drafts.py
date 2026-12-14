"""Isolated proposal evaluation and human-controlled local handoff.

No simulation changes the live Design. A receipt means a proposal is in a
review inbox. Acceptance, issue and professional responsibility stay outside
this adapter.
"""
from __future__ import annotations

import sqlite3
from copy import deepcopy
from decimal import Decimal

from .agent_protocol import PROFILE, digest, ensure, public, selectors_in
from .design import Field, Quad, Selector, _typed
from .values import parse_json_text, to_json_text

_REASONS = {"value": "test_alternative", "link": "resolve_reference", "rule": "test_rule",
            "request": "ask_at_origin", "interpretation": "check_units"}


def _candidate(agent, handle, frame, kind):
    origin, actual, value = agent._get(handle, "candidate")
    ensure((origin, actual) == (frame, kind), "unavailable")
    return value


def _scalar(value):
    if type(value) in (int, Decimal):
        return "number"
    if type(value) in (str, bool):
        return type(value).__name__
    return None


def _position_value(agent, draft, frame, current, prop):
    from .chains import validate_rule
    if draft["kind"] == "value":
        ensure(draft["candidate"] is None and draft["value_json"])
        value = parse_json_text(draft["value_json"])
        ensure(_scalar(value) and _scalar(value) == _scalar(current) and value != "")
        if isinstance(value, str):
            ensure(value.strip() and not value.lstrip().startswith(("=", "@", "javascript:")))
        return value
    ensure(draft["value_json"] is None)
    if draft["kind"] == "link":
        ensure(current is None or isinstance(current, dict) and current.get("@ref") == "item")
        target = _candidate(agent, draft["candidate"], frame, "item")
        return {"@ref": "item", "id": target}
    ensure(current is None or isinstance(current, dict) and "@carry" in current)
    key = _candidate(agent, draft["candidate"], frame, "rule_template")
    template = validate_rule(agent._templates[key])
    ensure(template["@carry"]["scope"]["id"] == agent.scope)
    return template


def _diagnostic(agent, frame, finding, draft):
    ensure(draft["mode"] == "diagnostic" and not any(
        draft[k] for k in ("target", "option", "value_json")))
    if draft["kind"] == "request":
        item = _candidate(agent, draft["subject"], frame, "item")
        prop = _candidate(agent, draft["property"], frame, "property")
        source = _candidate(agent, draft["candidate"], frame, "source")
        silent = finding.get("input", finding)
        ensure(finding.get("kind") in ("silent_hop", "missing_link", "open_bound") and
               (item, prop) == (silent.get("item"), silent.get("property")))
        return (dict(request=dict(item=item, property=prop, source=source), basis=finding,
                     status="editor_review_required"), [frame], True, ["diagnostic_only"])
    ensure(draft["subject"] is None and draft["property"] is None and finding.get("limitation"))
    name = _candidate(agent, draft["candidate"], frame, "interpretation")
    spec = agent._get(frame, "frame")
    resolved = dict(agent._frame(spec), interpretation=name, interpretation_version="1")
    r = agent._new_engine(agent._design.read(agent.at, **spec), resolved).chain_report()
    return dict(original=finding, diagnostic=r, interpretation=resolved), [frame], r["complete"], [
        "diagnostic_only"]


def simulate(agent, draft):
    from .chains import compare_chains, validate_values
    ensure(_REASONS[draft["kind"]] == draft["reason"])
    frame, finding = agent._get(draft["entry"], "entry")
    basis = draft["basis"]
    ensure(basis and len(set(basis)) == len(basis))
    refs = set(selectors_in(finding))
    for handle in basis:
        tag, _ = agent._objects.get(handle, (None, None))
        if tag == "proof":
            ensure(agent._get(handle, tag) == (frame, draft["entry"]), "unavailable")
        else:
            f, sel = agent._get(handle, "citation")
            ensure(f == frame and sel in refs, "unavailable")
    if draft["kind"] in ("request", "interpretation"):
        return _diagnostic(agent, frame, finding, draft)
    ensure(draft["mode"] in ("submitted", "projected"))
    projected = draft["mode"] == "projected"
    ensure(not projected or agent._projected, "unsupported")
    origin = agent._get(frame, "frame")
    ensure(origin["mode"] in ("base", "preview"), "unsupported")
    option = agent._get(draft["option"], "study")
    trial = deepcopy(agent._design)
    ensure(option not in trial._lines, "unsupported")
    ensure(not any(e.ref.source == agent._proposal_source for e in trial._through(agent.at)),
           "unsupported")
    target = current = None
    if draft["target"]:
        ensure(draft["subject"] is None and draft["property"] is None)
        target_frame, target = agent._get(draft["target"], "citation")
        ensure(target_frame == frame and target in refs and target.prop, "unavailable")
        item, prop = target.ref.item, target.prop
        field = Field(item, target.ref.source, prop)
        ps = trial.read(agent.at, **origin).get(field, ())
        ensure(len(ps) == 1 and ps[0].state == "stated" and ps[0].origins == {target},
               "stale_assumption")
        current = ps[0].value
    else:
        ensure(not projected and draft["kind"] in ("link", "rule"))
        item = _candidate(agent, draft["subject"], frame, "item")
        prop = _candidate(agent, draft["property"], frame, "property")
        ensure(item == finding.get("item") or any(r.ref.item == item for r in refs))
    value = _position_value(agent, draft, frame, current, prop)
    ensure(not target or _typed(value) != _typed(current))
    source = agent._proposal_source
    context = "draft-" + digest([agent._revision, item, prop, value])[:20]
    trial.declare(Quad(option, context, source, None), agent.at, agent.project, group=option + "-set")
    proposal = Selector(Quad(item, context, source, option), prop)
    trial.state(proposal.ref, agent.at, validate_values({prop: value}))
    spec = dict(mode="preview", project=agent.project,
                members=[*origin.get("members", []), option])
    rows = trial.read(agent.at, **spec)
    engine = agent._read(frame)
    before = engine.chain_report()
    submitted = agent._new_engine(rows, agent._frame(spec)).chain_report()
    result = dict(communication=dict(source=source, context=context, at=agent.at, audience=[],
                                     option=option, group=option + "-set"),
                  submitted=compare_chains(before, submitted), proposal=public(proposal),
                  value_json=to_json_text(value), target=public(target), basis=public(refs),
                  submitted_frame=agent._frame(spec), effect="no_project_write",
                  review_required=["issuer", "shared_impact", "specialist"])
    complete = before["complete"] and submitted["complete"]
    if target:
        reach = engine.reach(target)
        result["reach"] = reach
        complete = complete and reach["complete"]
    if projected:
        trial.simulate(agent.at, spec, target, proposal)
        del rows[field]
        conditional = agent._new_engine(rows, agent._frame(spec)).chain_report()
        result["projected"] = compare_chains(before, conditional)
        result["assumption"] = agent._put("assumption", (frame, submitted, conditional))
        result["assumed_actor"] = target.ref.source
        complete = complete and conditional["complete"]
    # The review package contains exact selectors and full consequences,
    # never a prompt, cursor, model-chosen issuer or authorization token.
    if complete and agent._perspective == "record" and not (
            before.get("ambiguous") or submitted.get("ambiguous") or
            projected and conditional.get("ambiguous")):
        package = public(dict(profile=PROFILE, kind=draft["kind"], purpose=draft["reason"],
                              project=agent.project, frame=agent._frame(origin), revision=agent._revision,
                              before=before, submitted=submitted, projected=conditional if projected else None,
                              finding=finding, proposal={k: v for k, v in result.items() if k != "assumption"}))
        result["review"] = dict(handle=agent._put("review", package), digest=digest(package),
                                status="human_review_required")
    return result, [frame], complete, ["hypothetical", "no_project_write"]


class ReviewInbox:
    """A local human-controlled handoff, separate from all model-callable tools.

    One SQLite transaction inserts an immutable draft and its matching receipt.
    There is no issuer for live project records here.
    """
    def __init__(self, path):
        self.path = path
        db = sqlite3.connect(path)
        try:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS drafts
                    (request TEXT PRIMARY KEY, digest TEXT NOT NULL, receipt TEXT UNIQUE NOT NULL,
                     package TEXT NOT NULL)""")
        finally:
            db.close()

    def receipt(self, request, expected):
        db = sqlite3.connect(self.path)
        try:
            row = db.execute("SELECT digest, receipt FROM drafts WHERE request=?", (request,)).fetchone()
            if row:
                ensure(row[0] == expected, "stale_basis")
                return row[1]
        finally:
            db.close()

    def handoff(self, agent, request, handle, expected, *, checkpoint=None):
        """Store for human review. A retry with the same key and digest is idempotent."""
        ensure(isinstance(request, str) and 0 < len(request) <= 128)
        callback = checkpoint or (lambda step: None)
        db = sqlite3.connect(self.path)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                agent._check()
                old = db.execute("SELECT digest,receipt FROM drafts WHERE request=?", (request,)).fetchone()
                if old:
                    ensure(old[0] == expected, "stale_basis")
                    return old[1]
                package = agent.review(handle, expected)
                receipt = digest([request, expected])
                callback("before_insert")
                db.execute("INSERT INTO drafts VALUES(?,?,?,?)",
                           (request, expected, receipt, to_json_text(package)))
                callback("before_commit")
                agent.review(handle, expected)
            callback("after_commit")
            return receipt
        finally:
            db.close()
