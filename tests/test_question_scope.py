"""Tend's local planner is testable without a database or a provider."""

import pytest
from attedra_ref.design import Design, Quad
from attedra_ref.errors import WriteError

from tend.study import Statement, Study


@pytest.fixture
def study():
    design = Design(maintain=False)
    for source, version in (("editor", "v2"), ("artist", "v1")):
        Statement(1, [], {"version": version}).submit(
            design, "launch", Quad("deck", source + "-1", source, None)
        )
    design.declare(Quad("sync", "options", "minutes", None), 2, "launch", "choices")
    design.state(Quad("deck", "proposal", "artist", "sync"), 3, {"version": "v2"})
    return Study(design, "launch", 4, {"deck": "Pitch deck", "sync": "Sync files"}, [])


@pytest.mark.parametrize("guided", [False, True])
def test_explicit_scope_and_visible_labels(study, guided):
    answer = study.ask("Which conflicts involve Pitch deck?", guided=guided)
    assert answer["question_scope"]["items"] == ["deck"]
    assert answer["question_scope"]["comparisons"] == 1
    assert answer["data"]["findings"][0]["property"] == "version"
    assert answer["citations"]
    for question in (
        "What version is pr:nd-aad/attedra/99?",
        "What version is issue:nd-aad/attedra/99?",
        "Which conflicts involve Pitch deck and issue:nd-aad/attedra/99?",
        "What version is Unlisted deck?",
        "What is the version of Pitch deck 2?",
        "Which conflicts affect Unlisted deck?",
    ):
        result = study.ask(question, guided=guided)
        assert result["intent"] == "clarify" and not result["complete"]
        assert result["warnings"] == ["unresolved_subject"]
        assert not result["citations"] and "findings" not in result["data"]


@pytest.mark.parametrize("guided", [False, True])
def test_only_complete_option_names_can_create_a_review(study, tmp_path, guided):
    for name in ("Sync files", "sync"):
        assert study.ask(f"Prepare {name}", guided=guided)["data"]["selected"] == "sync"
    assert study.ask("Which option should we recommend?", guided=guided)["data"]["selected"] == "sync"
    inbox = tmp_path / "reviews.db"
    for question in (
        "Prepare Sync-99", "Prepare: Sync-99", "Sync-99, prepare",
        "Prepare Sync files and Missing files", "Recommend Sync files 2",
    ):
        result = study.ask(question, guided=guided)
        assert result["intent"] == "clarify" and not result["complete"]
        assert "review" not in result["data"]
        with pytest.raises(WriteError, match="no_reviewable_package"):
            study.ask(question, guided=guided, inbox=inbox, request_key="draft")
    assert not inbox.exists()


def test_subject_guard_uses_only_the_authorized_snapshot(study):
    subject = "pr:nd-aad/attedra/7"
    Statement(4, ["alex"], {"state": "open"}).submit(
        study.design, study.project, Quad(subject, "ev:gh:7", "ghlog:nd-aad/attedra", None)
    )
    study.labels[subject] = "Ledger changes"
    for name in (subject, "Ledger changes"):
        question = f"What state is {name}?"
        assert "open" in study.ask(question, participant="alex")["answer"]
        assert "open" not in str(study.ask(question, participant="lee"))
    agent = study.agent(grant=lambda: False)
    assert agent.ask("Prepare Sync-99")["error"]["code"] == "unavailable"
