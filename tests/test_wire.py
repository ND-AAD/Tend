"""The correspondence projection stays on base while Tend exposes exact quad citations."""
import json

import fakes
import pytest
from attedra_ref import adapter
from attedra_ref.errors import WriteError
from fakes import mail, mention, proposal
from gh import pr_event
from test_mail import DANA, NICK, _ask, _commit

from tend import ingest_github, wire

CUTOFF = "2026-11-11T09:00Z"


def request_review(app):
    event = pr_event("review_requested", requested_reviewer={"login": "ND-AAD"})
    ingest_github.ingest("pull_request", event, app.cfg, app.ledger, app.projector)
    return app.ledger.active_claims()[0]


def test_structured_brief_survives_rebuild_and_preserves_selectors(app):
    claim = request_review(app)
    brief = app.brief(CUTOFF)
    report = json.loads(json.dumps(brief.as_dict()))
    assert report["wire_version"] == "0.2.0"
    assert report["origin_format"] == "0.1.0"
    assert report["design"] == {"mode": "base"}
    assert report["cutoff"] == CUTOFF and report["changed"] == []
    line, = report["lines"]
    assert line["claim_id"] == claim.id
    unit, act = line["citations"]
    assert unit == {"@ref": "assertion", "item": claim.subject_id, "source": "elig:" + app.cfg.owner_id,
                    "context": "expctx:" + claim.id, "option": None, "property": "review_by_owner"}
    assert act["option"] is None
    assert wire.resolve(app.session, unit)["values"] == {"review_by_owner": "submitted"}
    record = wire.resolve(app.session, act)
    assert record["origin_format"] == adapter.LEGACY and record["recorded_by"] == "tend"
    target, = record["values"]["@targets"]
    assert {**target, "property": unit["property"]} == unit
    assert wire.resolve(app.session, {**act, "support": target, "property": unit["property"]}) == record
    assert wire.resolve(app.session, {**act, "support": target, "property": "nonexistent"}) is None
    assert wire.resolve(app.session, {**unit, "property": "nonexistent"}) is None
    assert wire.resolve(app.session, {**unit, "item": "missing"}) is None
    app.projector.rebuild("test")
    assert app.brief(CUTOFF).as_dict() == report


def test_option_cannot_alias_base_even_in_a_nested_support():
    base = wire.base_ref("item|event|stream")
    for ref, code in [
        ({k: v for k, v in base.items() if k != "option"}, "missing_option"),
        ({**base, "option": "proposal"}, "legacy_unrepresentable"),
        ({**base, "support": {**base, "option": "proposal"}}, "legacy_unrepresentable"),
        ({**base, "source": "stream#prop"}, "legacy_unrepresentable"),
    ]:
        with pytest.raises(WriteError) as exc:
            wire.resolve(None, ref)     # no call to the SQL Session
        assert exc.value.code == code


@pytest.mark.parametrize("token", ["|", "#", "^support:", "->", "\x00"])
def test_reserved_coordinates_rejected_before_read(token):
    base = wire.base_ref("item|event|stream")
    for key in ("item", "context", "source"):
        unsafe = {**base, key: f"left{token}right"}
        for ref in (unsafe, {**base, "support": unsafe}):
            with pytest.raises(WriteError, match="legacy_unrepresentable"):
                wire.resolve(None, ref)


def test_exact_uses_whole_triples_without_losing_selectors():
    prop = "status#live|value^support:proof->answer"
    target = {"@ref": "assertion", "item": "request", "context": "by", "source": "owner"}
    records = {
        "act|sent|sender": {"@action": "establish", "@targets": [target]},
        "request|by|owner": {prop: True},
    }

    class WholeRecords:
        def read(self, name, args):
            assert name == "exact"
            return {"status": "found", "values": records[args["ref"]]}

    session = WholeRecords()
    ref = {**wire.base_ref("act|sent|sender"), "support": {**target, "option": None}, "property": prop}
    assert wire.resolve(session, ref)["values"]["@action"] == "establish"
    assert wire.resolve(session, {**ref, "property": "missing"}) is None
    assert wire.resolve(session, {**ref, "support": {**ref["support"], "source": "other"}}) is None
    for selector in ({"property": "nested"}, {"support": ref["support"]}):
        with pytest.raises(WriteError, match="legacy_unrepresentable"):
            wire.resolve(None, {**ref, "support": {**ref["support"], **selector}})


def test_overlapping_snooze_is_not_an_empty_list(app):
    claim = request_review(app)
    app.owner_act("snooze", claim.id, "2026-11-10T20:00Z", until="2026-11-11T08:00Z")
    brief = app.brief("2026-11-11Z")
    line, = brief.section("Needs review")
    assert "snooze" in line.text and line.claim_id == claim.id
    assert "Nothing open" not in brief.render()
    assert all(wire.resolve(app.session, ref) for ref in line.citations)


def test_unqualified_guess_does_not_explain_snoozed_or_withdrawn_work(app):
    ex = fakes.Extractor({
        "m1": [_commit()],
        "reply": [proposal("statement", "I sent the deck", [mention("the revised Acme deck")], "delivered", True)],
    })
    ing = app.mail(ex, fakes.Resolver(fakes.by_name))
    claim, = ing.ingest(_ask()).written
    delivery, = ing.ingest(mail("reply", "t1", DANA, [NICK], "2026-11-10T10:00:00-08:00",
                                "I sent the deck")).written
    app.ledger.update_claim(delivery, flags=["low_confidence"])
    app.owner_act("snooze", claim, "2026-11-10T11:00-08:00", until="2026-11-12Z")
    assert not app.brief(CUTOFF).lines
    app.owner_act("withdraw", claim, "2026-11-11T10:00Z")
    assert not app.brief("2026-11-13Z").lines


def test_rejected_requests_still_cite_their_issuance(app):
    ex = fakes.Extractor({"m1": [_commit(quote="not found")]})
    app.mail(ex, fakes.Resolver(fakes.by_name)).ingest(_ask())
    line, = app.brief(CUTOFF).section("Could not place")
    issuance, = line.citations
    assert issuance["option"] is None
    assert wire.resolve(app.session, issuance)["values"]["message_id"] == "m1"


def test_closure_of_an_ask_cites_attedras_qualifying_reply(app):
    ex = fakes.Extractor({
        "m1": [_commit(form="ask")],
        "reply": [proposal("statement", "I sent the deck", [mention("the revised Acme deck")], "delivered", True)],
    })
    ing = app.mail(ex, fakes.Resolver(fakes.by_name))
    request, = ing.ingest(_ask()).written
    delivery, = ing.ingest(mail("reply", "t1", NICK, [DANA], "2026-11-10T10:00:00-08:00",
                                "I sent the deck")).written
    app.ledger.update_claim(delivery, flags=["low_confidence"])
    line, = app.brief(CUTOFF).section("Closed on my best reading")
    assert line.claim_id == request and "I sent the deck" in line.text
    expectation, evidence = line.citations
    assert expectation["property"] == evidence["property"] == "delivered"
    assert wire.resolve(app.session, expectation)["values"]["delivered"] == {"@ask": True}
    assert wire.resolve(app.session, evidence)["values"]["delivered"] is True
    assert not app.brief("2026-11-10T09:30-08:00").section("Closed on my best reading")


def test_missing_citation_cannot_silently_clear_the_list(app, monkeypatch):
    claim = request_review(app)
    monkeypatch.setattr(wire, "resolve", lambda *args: None)
    brief = app.brief(CUTOFF)
    assert not brief.lines
    assert "Nothing open" not in brief.render()
    assert claim.id in brief.notices[0] and "tend audit" in brief.notices[0]
    assert app.ledger.revisions("ungrounded_line")
