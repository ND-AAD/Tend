"""Tend must agree with the pinned engine before storing a provider event or a deadline."""
from datetime import timedelta

import fakes
import pytest
from gh import pr_event, review_submitted

from tend import deadlines, ingest_github, instants

SENT = "2026-11-10T09:00:00-08:00"
NICK = "nick@example.com"
DANA = "dana@acme.com"


@pytest.mark.parametrize("bad", [
    "2026-11-10+14:01", "2026-11-10-15:00", "2026-11-10T09:00+01:60",
    "2026-11-10T09:00:00Z\n", "２０２６-11-10Z", "2026-11-10T09:00", [],
])
def test_invalid_instants(bad):
    with pytest.raises(ValueError):
        instants.parse(bad)


def test_interval_precision_is_preserved():
    assert instants.parse("2026-11-10+14:00")[0].hour == 10
    start, end = instants.parse("2026-11-10T09:00:00.250Z")
    assert end - start == timedelta(milliseconds=1)
    before = "2026-11-10T09:00:00.1234567Z"
    after = "2026-11-10T09:00:00.1234568Z"
    assert instants.sort_key(before) < instants.sort_key(after)
    assert instants.after(after, before)
    assert instants.at_or_after("2026-11-10T09:00:00Z", "2026-11-10T09:00Z")
    assert not instants.after("2026-11-10T09:00:30Z", "2026-11-10T09:00Z")
    assert instants.add_hours(before, 72) == "2026-11-13T09:00:00.1234567+00:00"


@pytest.mark.parametrize("value,sent", [
    ("2026-11-31", SENT), ("2026-11-10T25:00", SENT), ("2026-11-10T15:60", SENT),
    ("2026-11-11", "2026-11-10T09:00:00+15:00"), ([], SENT),
])
def test_invalid_deadline_is_an_audit_refusal(value, sent):
    with pytest.raises(deadlines.DeadlineRefused):
        deadlines.resolve("at 3pm", value, sent)


def test_malformed_time_is_rejected_before_extraction_or_writes(app):
    bad = "2026-11-10T09:00:00+01:60"
    extractor = fakes.Extractor({})
    with pytest.raises(ValueError):
        app.mail(extractor, None).ingest(fakes.mail("m", "t", DANA, [NICK], bad, "Hi"))
    with pytest.raises(ValueError):
        ingest_github.ingest("pull_request", pr_event("opened", at=bad), app.cfg, app.ledger, app.projector)
    assert not extractor.seen
    assert not app.ledger.messages()
    assert not app.ledger.unprojected()


def test_a_bad_proposal_does_not_hide_the_rest_of_the_message(app):
    quote = "Send the deck by November 31"
    request = fakes.proposal("commitment", quote, [fakes.mention("deck")], "delivered", True,
                             obligated=NICK, party=DANA, deadline={"text": "by November 31", "value": "2026-11-31"})
    extractor = fakes.Extractor({"m": [
        [], {**request, "property": []}, {**request, "subject": False},
        {**request, "mentions": [{**fakes.mention("deck"), "kind": {}}]}, request,
    ]})
    resolver = fakes.Resolver(lambda m, c, seed: [] if seed == 0 else fakes.by_name(m, c, seed))
    out = app.mail(extractor, resolver).ingest(fakes.mail("m", "t", DANA, [NICK], "2026-11-10T09:00-08:00", quote))
    assert [n for n, _ in out.refused] == [0, 1, 2, 3]
    assert len(app.ledger.revisions("invalid_vote")) == 1
    assert app.ledger.message(out.message_id)["sent_at"] == "2026-11-10T09:00-08:00"
    claim = app.ledger.claim(out.written[0])
    assert claim.deadline is None and "deadline_unchecked" in claim.flags
    line, = app.brief("2026-11-11Z").section("Your commitments")
    assert 'they said "by November 31" (date not checked)' in line.text
    assert not app.projector.quarantined()


def test_missing_deadline_words_are_not_attributed_to_the_sender(app):
    quote = "Send the deck"
    request = fakes.proposal("commitment", quote, [fakes.mention("deck")], "delivered", True,
                             obligated=NICK, party=DANA, deadline={"text": "tomorrow", "value": "2026-11-11"})
    app.mail(fakes.Extractor({"m": [request]}), fakes.Resolver(fakes.by_name)).ingest(
        fakes.mail("m", "t", DANA, [NICK], SENT, quote))
    line, = app.brief("2026-11-11Z").section("Your commitments")
    assert "date not checked" in line.text and "tomorrow" not in line.text


def test_fractional_github_events_keep_their_order_during_replay(app):
    first = "2026-11-10T12:00:00.1234567Z"
    second = "2026-11-10T12:00:00.1234568Z"
    ingest_github.ingest("pull_request_review", review_submitted(at=second), app.cfg, app.ledger, app.projector)
    request = pr_event("review_requested", at=first, requested_reviewer={"login": "ND-AAD"})
    ingest_github.ingest("pull_request", request, app.cfg, app.ledger, app.projector)
    assert len(app.brief(first).section("Your commitments")) == 1
    assert not app.brief(second).section("Your commitments")
    assert not app.projector.quarantined()
