"""Owner-facing work keeps Attedra's shared identities and structural actions."""

import json

import pytest
from attedra_ref.agent_protocol import public
from attedra_ref.design import Design, Quad

from tend.brief import Brief
from tend.study import Study


def test_one_shared_duty_keeps_both_decisions_and_their_original_numbers():
    design = Design(maintain=False)
    first = Quad("launch", "first", "owner", None)
    second = Quad("launch", "second", "owner", None)
    for option in ("sync", "check"):
        design.declare(Quad(option, "open", "owner", None), 1, "launch", option + "-set")
        design.state(Quad("art", "proposal", "artist", option), 2, {"version": "v2"})
    design.state(Quad("art", "extra", "artist", "check"), 2, {"format": "png"})
    design.direct(first, 3, "sync")
    design.direct(second, 4, "check")

    def brief(at):
        project = Study(design, "launch", at, {"art": "Artwork"}, []).work()
        return Brief("now", projects=[project])

    def version(at):
        project, = json.loads(json.dumps(brief(at).as_dict()))["projects"]
        row, = [d for d in project["duties"] if d["field"]["prop"] == "version"]
        return row

    row = version(4)
    assert len(brief(4).projects[0]["duties"]) == 2
    assert row["expectation"] == public(design.adoption(first, 4)["duties"][0][0].expectation)
    assert [(d["directive"], d["number"]) for d in row["supporting_decisions"]] == [
        (public(first), 1), (public(second), 2)
    ]
    assert row["citations"][0] == public(first)
    assert public(second) in row["citations"]
    assert {r["option"] for r in row["citations"] if r.get("property") == "version"} == {"sync", "check"}
    text = brief(4).render()
    assert text.count("Artwork • version → v2") == 1
    assert "sync #1, check #2" in text
    design.cancel(Quad("launch", "cancel", "owner", None), 5, first)
    assert version(5)["supports"] == [public(second)]
    assert version(5)["number"] == 2
    assert version(4) == row
    design.state(Quad("art", "issue", "artist", None), 6, {"version": "v2"})
    remaining, = brief(6).projects[0]["duties"]
    assert remaining["field"]["prop"] == "format"


@pytest.mark.parametrize("active,verb", [(True, "connect"), (False, "disconnect")])
def test_connection_duty_names_both_endpoints_in_brief_and_answers(active, verb):
    design = Design(maintain=False)
    if not active:
        design.connection(Quad("membership", "base", "register", None), 0, "launch", "deck")
    design.declare(Quad("sync", "open", "owner", None), 1, "launch", "choices")
    design.connection(Quad("membership", "proposal", "register", "sync"), 2, "launch", "deck", active)
    design.state(Quad("art", "proposal", "artist", "sync"), 2, {"version": "v2"})
    design.direct(Quad("launch", "adopt", "owner", None), 3, "sync")
    study = Study(design, "launch", 3, {"art": "Artwork"}, [])
    brief = Brief("now", projects=[study.work()])
    answer = study.ask("Which approved changes remain outstanding?")
    for text in (brief.render(), answer["answer"]):
        assert f"{verb.capitalize()} launch → deck" in text
        assert "Artwork • version → v2" in text
        assert "connection → edge" not in text
    for result in (brief.projects[0], answer["data"]["decisions"][0]):
        edge, = [d for d in result["duties"] if d["field"]["edge"]]
        assert edge["act"] == {
            "kind": verb, "connection": {"@ref": "connection", "from": "launch", "to": "deck"}
        }
        assert edge["proposed"]["value"] is active
