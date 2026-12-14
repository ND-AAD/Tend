"""Tend's owner workflows on the pinned native PostgreSQL session."""

import json

import pytest
from attedra_ref.errors import WriteError
from gh import pr_event

from tend import ingest_github, projects
from tend.app import App


def at(day):
    return f"2026-11-{day:02d}T10:00:00Z"


def item(x):
    return {"@ref": "item", "id": x}


def entry(day, subject, source, values, option=None):
    return {
        "at": at(day),
        "record": dict(item=subject, context=f"rev-{day}", source=source, option=option, values=values),
    }


def option(project="launch"):
    return [
        entry(3, "choices", "minutes", {"@action": "declare_set", "@project": item(project)}),
        entry(3, "sync", "minutes", {"@action": "declare_option", "@set": item("choices"), "@parents": []}),
    ]


def plan():
    return {
        "labels": {"sync": "Sync files", "art": "Artwork", "deck": "Pitch deck"},
        "entries": [
            entry(
                1,
                "membership",
                "register",
                {"@action": "connect", "@connection": {"@ref": "connection", "from": "launch", "to": "deck"}},
            ),
            entry(
                1,
                "rule",
                "register",
                {
                    "carry": {
                        "@carry": {
                            "scope": item("launch"),
                            "along": "attachment",
                            "toward": "referrer",
                            "pairs": [["version", "version", "equal"]],
                        }
                    }
                },
            ),
            entry(1, "deck", "editor", {"version": "v2", "attachment": item("art")}),
            entry(2, "art", "artist", {"version": "v1"}),
            *option(),
            entry(4, "art", "artist", {"version": "v2"}, "sync"),
        ],
    }


def test_chain_option_review_and_capture(app, tmp_path):
    projects.ingest(app, "launch", plan())
    projects.ingest(app, "launch", plan())  # exact retry
    assert app.projects() == ["launch"]
    study = app.study("launch", at(5))
    report = study.report()
    assert report == study.report(method="sql")
    (finding,) = report["findings"]
    assert finding["item"] == "deck" and finding["distance"] == 1
    assert all("option" in s["end"] for s in finding["sides"])
    assert study.report("preview", members=["sync"])["findings"] == []
    assert len(study.agent().tools()) == 7
    answer = app.ask("What depends on Artwork?", project="launch", cutoff=at(5))
    assert answer["data"]["affected"] == ["deck"]
    inbox = str(tmp_path / "drafts.sqlite")
    opts = dict(project="launch", cutoff=at(5), inbox=inbox, request_key="alignment")
    receipt = app.ask("Prepare Sync files", **opts)["receipt"]
    assert app.ask("Prepare Sync files", **opts)["receipt"] == receipt
    b = app.brief(at(5))
    assert b.projects[0]["duties"] == []
    assert "Pitch deck • version differs" in b.render()
    assert b.projects[0]["findings"][0]["citations"]
    review = projects.review(app, "launch", "sync", at(5))
    assert review["review"]["comparison"]["chains"]["cleared"]
    with pytest.raises(WriteError, match="stale_basis"):
        projects.review(app, "launch", "sync", at(5), approve_digest="wrong")
    decision = projects.review(app, "launch", "sync", at(5), approve_digest=review["digest"])
    assert decision["adoption"]["standing"] == "accepted"
    assert app.study("launch", at(5)).report("directed")["findings"] == []
    assert app.study("launch", at(5)).report()["findings"] == [finding]
    assert "Artwork" in app.brief(at(5)).render()
    assert app.brief(at(4)).projects[0]["duties"] == []
    projects.ingest(app, "launch", {"entries": [entry(6, "art", "artist", {"version": "v2"})]})
    assert not app.brief(at(6)).projects[0]["duties"]
    assert app.brief(at(5)).projects[0]["duties"]
    app.projector.rebuild()
    other = App(app.cfg)
    try:
        assert other.study("launch", at(6)).report()["findings"] == []
        with projects.account(other, "launch") as (s, settings):
            assert not any(s.audit().values())
            assert s.recorded_history("launch")["chains"]
        assert other.conn.execute("SELECT current_schema()").fetchone()[0] == other.projector.schema
    finally:
        other.close()


def test_no_implicit_base_or_cross_project_writes(app):
    bad = plan()
    del bad["entries"][-1]["record"]["option"]
    with pytest.raises(ValueError):
        projects.ingest(app, "launch", bad)
    assert not app.projects()
    with pytest.raises(WriteError, match="wrong_project"):
        projects.ingest(app, "other", plan())
    assert not app.projects()
    assert app.conn.execute("SELECT current_schema()").fetchone()[0] == app.projector.schema


def test_personal_github_and_sync_after_ledger_rewrite(app):
    event = pr_event("opened", at=at(1))
    ingest_github.ingest("pull_request", event, app.cfg, app.ledger, app.projector)
    c = next(x for x in app.ledger.active_claims() if x.property == "state")
    reply = app.ask(f"What state is {c.subject_id}?", cutoff=at(2))
    assert reply["intent"] == "trace" and "open" in reply["answer"]
    assert app.ask("What remains?")["intent"] == "brief"
    assert not app.projects()
    projects.ingest(app, "launch", {"track": [c.subject_id]})
    assert "open" in app.ask(f"What state is {c.subject_id}?", project="launch")["answer"]
    app.ledger.supersede_claim(c.id, "test", "corrected", value="closed")
    assert "closed" in app.ask(f"What state is {c.subject_id}?", project="launch")["answer"]
    app.ledger.drop_claim(app.ledger.successor(c.id), "test", "bad claim")
    assert not app.study("launch").report()["findings"]
    with projects.account(app, "launch") as (s, settings):
        assert not any(s.audit().values())
    json.dumps(app.brief().as_dict())


def test_approval_replay_release_and_cancel(app):
    projects.ingest(app, "launch", plan())
    review = projects.review(app, "launch", "sync", at(5))
    checksum = review["digest"]
    first = projects.review(app, "launch", "sync", at(5), approve_digest=checksum)
    assert first == projects.review(app, "launch", "sync", at(5), approve_digest=checksum)
    assert len(app.ledger.revisions("direct_option")) == 1
    assert projects.change_decision(app, "launch", checksum, at(6), duty=1)["standing"] == "released"
    assert not app.brief(at(6)).projects[0]["duties"]
    assert projects.change_decision(app, "launch", checksum, at(6), duty=1)["standing"] == "released"
    assert len(app.ledger.revisions("release")) == 1
    assert app.study("launch", at(6)).report()["findings"]
    assert projects.change_decision(app, "launch", checksum, at(7))["standing"] == "withdrawn"


def test_archive_recovers_into_fresh_store(app):
    projects.ingest(app, "launch", plan())
    bundle, checksum = projects.archive(app, "launch")
    with pytest.raises(WriteError, match="unverified_archive"):
        projects.restore(app, bundle, "bad")
    with pytest.raises(WriteError, match="destination_not_empty"):
        projects.restore(app, bundle, checksum)
    # Keep the original isolated schema, simulating recovery of the registry in an empty DB.
    app.conn.execute("UPDATE ledger.projects SET id='original' WHERE id='launch'")
    assert not any(projects.restore(app, json.loads(json.dumps(bundle)), checksum).values())
    assert app.study("launch", at(5)).report()["findings"]
    assert projects.archive(app, "launch")[1] == checksum


def test_real_event_can_capture_only_after_an_explicit_decision(app):
    event = pr_event("opened", at=at(1), author="nd-aad", sender="nd-aad")
    ingest_github.ingest("pull_request", event, app.cfg, app.ledger, app.projector)
    c = next(x for x in app.ledger.active_claims() if x.property == "state")
    changes = [*option(), entry(4, c.subject_id, "ghlog:nd-aad/attedra", {"state": "merged"}, "sync")]
    projects.ingest(app, "launch", {"track": [c.subject_id], "entries": changes})
    assert app.brief(at(4)).section("Your commitments")
    review = projects.review(app, "launch", "sync", at(5))
    projects.review(app, "launch", "sync", at(5), approve_digest=review["digest"])
    b = app.brief(at(5))
    assert b.section("Your commitments") and b.projects[0]["duties"]
    event = pr_event("closed", at=at(6), merged=True, author="nd-aad", sender="nd-aad")
    ingest_github.ingest("pull_request", event, app.cfg, app.ledger, app.projector)
    b = app.brief(at(6))
    assert not b.section("Your commitments") and not b.projects[0]["duties"]
    answer = app.ask("What has been captured?", project="launch", cutoff=at(6))
    assert answer["data"]["decisions"][0]["duties"][0]["evidence"][0]["context"].startswith("ev:gh:")
    assert app.brief(at(5)).projects[0]["duties"]


def test_participant_and_duplicate_times(app):
    entries = []
    for source, audience, version in [("editor", ["alex"], "2"), ("designer", ["lee"], "1")]:
        entries += [
            entry(1, source, source, {"@distribution": list(map(item, audience))}),
            entry(
                1,
                "membership",
                source,
                {"@action": "connect", "@connection": {"@ref": "connection", "from": "launch", "to": "deck"}},
            ),
            entry(1, "deck", source, {"version": version}),
        ]
    projects.ingest(app, "launch", {"entries": entries})
    assert len(app.study("launch", at(2)).report()["findings"]) == 1
    assert app.study("launch", at(2)).report(participant="alex")["findings"] == []
    answer = app.ask("What version is deck?", project="launch", cutoff=at(2), participant="alex")
    assert "editor" in answer["answer"] and "designer" not in json.dumps(answer)
    with pytest.raises(WriteError, match="use_participant_reports"):
        app.study("launch").compare({"mode": "base"}, {"mode": "directed"}, participant="alex")
    assert not app.study("launch", "2026-11-01T09:59Z").report()["findings"]


def test_cannot_import_and_approve_as_evidence(app):
    with pytest.raises(WriteError, match="reserved_correspondence"):
        projects.ingest(app, "launch", {"entries": [entry(1, "x", "corr:fake", {"done": True})]})
    with pytest.raises(WriteError, match="review_required"):
        projects.ingest(app, "launch", {"entries": [entry(1, "launch", "me", {"@action": "direct_option"})]})
    assert not app.projects()


def test_proposal_host_checks_grant_and_issues_only_reviewed_option(app):
    data = plan()
    data["entries"][1]["record"]["values"]["carry"]["@carry"]["pairs"] = [["done", "done", "equal"]]
    data["entries"][2]["record"]["values"] = {"done": True, "attachment": item("art")}
    data["entries"][3]["record"]["values"] = {"done": False}
    projects.ingest(app, "launch", data)
    with (
        pytest.raises(WriteError, match="unavailable"),
        projects.proposal_host(app, "launch", "owner", lambda *args: False),
    ):
        pytest.fail("access denied")
    agent = app.study("launch", at(5)).agent()
    result = agent.ask("What happens if we change Artwork?")
    review = result["data"]["simulation"]["review"]
    args = agent, "req-1", review["handle"], review["digest"]

    def allow(principal, operation, name):
        return principal == "owner" and (name == "launch" or (operation == "install" and name is None))

    with projects.proposal_host(app, "launch", "owner", allow) as host:
        host.install()
        with pytest.raises(WriteError, match="unavailable"):
            host.receipt("other", "req-1", review["digest"])
        assert host.decide(*args, approve=True) == "approved"
    with projects.proposal_host(app, "launch", "owner", allow) as host:
        receipt = host.issue(*args)
        assert host.receipt("launch", "req-1", review["digest"]) == receipt
    assert app.study("launch").report()["findings"]
    assert not app.brief().projects[0]["duties"]


def test_shared_requirement_and_combination_stay_distinct(app):
    entries = [
        *option(),
        entry(3, "more", "minutes", {"@action": "declare_set", "@project": item("launch")}),
        entry(3, "check", "minutes", {"@action": "declare_option", "@set": item("more"), "@parents": []}),
        entry(
            3,
            "both",
            "minutes",
            {
                "@action": "declare_combination",
                "@project": item("launch"),
                "@parents": [item("sync"), item("check")],
            },
        ),
        entry(4, "art", "artist", {"version": "v2"}, "sync"),
        entry(4, "art", "artist", {"version": "v2"}, "check"),
        entry(4, "deck", "editor", {"version": "v2"}, "both"),
    ]
    projects.ingest(app, "launch", {"entries": entries})
    for name in ["sync", "check"]:
        checksum = projects.review(app, "launch", name, at(5))["digest"]
        projects.review(app, "launch", name, at(5), approve_digest=checksum)
    assert app.brief(at(5)).projects[0]["combinations_due"] == ["both"]
    with pytest.raises(WriteError, match="shared_duty"):
        projects.change_decision(app, "launch", checksum, at(6), duty=1)
    both = projects.review(app, "launch", "both", at(6))
    projects.review(app, "launch", "both", at(6), approve_digest=both["digest"])
    assert not app.brief(at(6)).projects[0]["combinations_due"]


def test_project_owner_must_match(app):
    projects.ingest(app, "launch", plan())
    app.cfg.owner_id = "person:other"
    with pytest.raises(WriteError, match="owner_mismatch"):
        app.study("launch")


def test_doubt_is_excluded_from_capture_and_reinstated_only_on_confirmation(app):
    event = pr_event("opened", at=at(1))
    ingest_github.ingest("pull_request", event, app.cfg, app.ledger, app.projector)
    c = next(x for x in app.ledger.active_claims() if x.property == "state")
    projects.ingest(app, "launch", {"track": [c.subject_id]})
    app.ledger.update_claim(c.id, flags=["low_confidence"])
    study = app.study("launch")
    assert not study.report()["complete"]
    assert any(c.id in note for note in study.notices)
    assert not any(f.prop == "state" for f in study.design.read(study.at))
    app.ledger.update_claim(c.id, flags=[])
    study = app.study("launch")
    assert study.report()["complete"]
    assert any(f.prop == "state" for f in study.design.read(study.at))
    with projects.account(app, "launch") as (s, _):
        assert not any(s.audit().values())
