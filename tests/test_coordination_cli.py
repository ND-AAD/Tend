"""Run the documented project workflow through the actual Tend command parser."""

import json
from pathlib import Path

import pytest
from attedra_ref.errors import WriteError

from tend import cli, projects
from tend.study import tick

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
WHEN = "2026-11-05T10:00:00Z"


def test_documented_commands(app, tmp_path, capsys):
    config = tmp_path / "config.toml"
    config.write_text(f'owner_id = "{app.cfg.owner_id}"\ndatabase_url = "{app.cfg.database_url}"\n')

    def run(*args, raw=False):
        cli.main(["--config", str(config), *args])
        output = capsys.readouterr().out
        return output.strip() if raw else json.loads(output)

    name = ("--project", "launch")
    assert run("projects") == []
    assert run("import", *name, str(EXAMPLES / "launch.json"))["project"] == "launch"
    assert run("projects") == ["launch"]
    assert run("report", *name, "--property", "version")["findings"]
    assert run("compare", *name, "--preview", "sync")["chains"]["cleared"]
    assert run("ask", *name, "What depends on Artwork?", "--json")["data"]["affected"] == ["deck"]
    question = "Which conflicts involve Pitch deck?"
    result = run("ask", *name, question, "--at", WHEN, "--guided", "--json")
    assert result == run("ask", *name, question, "--at", WHEN, "--json")
    assert result["question_scope"]["items"] == ["deck"]
    assert run("ask", *name, "What version is pr:nd-aad/attedra/99?", "--json")["intent"] == "clarify"
    assert run("ask", *name, "Prepare Sync-99", "--guided", "--json")["intent"] == "clarify"
    assert run(
        "ask",
        *name,
        "Prepare Sync files",
        "--json",
        "--inbox",
        str(tmp_path / "inbox.db"),
        "--request-key",
        "unique",
    )["receipt"]
    package = run("review", *name, "sync", "--at", WHEN)
    decision = run("direct", *name, "sync", package["digest"], "--at", WHEN)
    assert run("exact", *name, json.dumps(decision["directive"]))["values"]["@action"] == "direct_option"
    assert run("brief", "--json")["projects"][0]["duties"][0]["citations"][0] == decision["directive"]
    assert "Artwork • version → v2" in run("brief", raw=True)
    assert run("import", *name, str(EXAMPLES / "revision.json"))["records"]
    assert not run("brief", "--json")["projects"][0]["duties"]
    assert run("history", *name)["chains"]
    assert not any(run("audit", *name).values())
    assert not run("audit")["differences"]
    file = tmp_path / "project.json"
    assert len(run("export", *name, str(file), raw=True)) == 64
    assert file.stat().st_mode & 0o077 == 0
    with pytest.raises(SystemExit):
        run("export", *name, str(file))


def test_checksum_requires_the_same_project_record(app):
    doc = cli._load(EXAMPLES / "launch.json")
    projects.ingest(app, "launch", doc)
    package = projects.review(app, "launch", "sync", WHEN)
    projects.ingest(app, "launch", {"labels": {"deck": "Different label"}})
    with pytest.raises(WriteError, match="stale_basis"):
        projects.review(app, "launch", "sync", WHEN, approve_digest=package["digest"])
    assert not app.brief().projects[0]["duties"]


def test_duplicate_keys_and_clock(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"track": [], "track": ["other"]}')
    with pytest.raises(WriteError):
        cli._load(path)
    assert tick(WHEN) == tick("2026-11-05T11:00:00+01:00")
    assert tick("2026-11-05T10:00:00.000000001Z") == tick(WHEN) + 1
    with pytest.raises(ValueError):
        tick("2026-11-05T10:00:00.0000000001Z")


def test_malformed_owner_commands_cannot_poison_replay(app):
    with pytest.raises(ValueError):
        app.owner_act("snooze", "claim", WHEN, "2026-12-01+14:01")
    assert not app.ledger.owner_acts() and not app.ledger.unprojected()


def test_dependency_lookup_and_reindex_preserve_history(app):
    def run(*args):
        return cli.run(app, cli.parser().parse_args([*args, "--project", "launch"]))

    result = run("import", str(EXAMPLES / "launch.json"))
    assert result["maintenance"]["loaded_admissions"] == 0
    earlier = run("dependencies", "--item", "art", "--at", "2026-11-02Z")["candidates"]
    assert {r["ref"]["item"] for r in earlier} == {"art", "deck"}
    assert all(r["ref"]["option"] is None for r in earlier)
    before = run("history")
    run("reindex")
    assert run("history") == before
    assert run("dependencies", "--option", "sync")["candidates"]
    assert run("dependencies", "--property", "version")["candidates"]
    assert not any(run("audit").values())
