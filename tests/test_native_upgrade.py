"""Pinned dev2 exports against the actual PostgreSQL restore and CLI paths."""

import json
from pathlib import Path

import pytest
from attedra_ref.agent_protocol import digest
from attedra_ref.errors import WriteError
from attedra_ref.native_codec import digest as native_digest
from attedra_ref.native_codec import pack, unpack
from attedra_ref.values import parse_json_text, to_json_text

from tend import cli, projects
from tend.upgrade import convert_dev2

FIXTURES = Path(__file__).parent / "fixtures" / "dev2"
RECEIPTS = json.loads((FIXTURES / "receipts.json").read_text())
WHEN = "2026-11-05T10:00:00Z"


def load(name):
    path = FIXTURES / f"{name}.json"
    bundle = cli._load(path)
    assert digest(bundle) == RECEIPTS[path.name]
    return bundle


@pytest.mark.parametrize("case,tags,transfers", [("launch", 0, 0), ("carry", 1, 0), ("handover", 0, 1)])
def test_restore_dev2_on_fresh_account(app, case, tags, transfers):
    path = FIXTURES / f"{case}.json"
    bundle = load(case)
    sha = RECEIPTS[path.name]
    before = bundle["native"]["tables"]["assertions"]
    if tags or transfers:
        with pytest.raises(WriteError, match="admission_unverified"):
            projects.restore(app, bundle, sha)
        assert app.projects() == []
    args = cli.parser().parse_args(["restore", str(path), sha, "--from-dev2"])
    assert not any(cli.run(app, args).values())
    audit, = app.ledger.revisions("restore_dev2")
    assert audit["detail"]["original"] == sha
    assert audit["detail"]["carry_tags"] == tags
    assert audit["detail"]["handovers"] == transfers
    restored, digest_after = projects.archive(app, "launch")
    assert (digest_after == sha) == (case == "launch")
    assert audit["detail"]["native_sha256"] == restored["native_sha256"]
    after = restored["native"]["tables"]["assertions"]
    assert [r for r in before if r[8]] == [r for r in after if r[8]]
    assert len(app.brief(WHEN).projects[0]["duties"]) == 1 + tags
    with projects.account(app, "launch") as (session, _):
        assert not any(session.audit().values())
        if transfers:
            first, second = session.recorded_history("launch")["chains"]
            assert first["end"]["cause"] == "handed_over"
            assert not second["end"]
    # A second decision is unnecessary. The original can still be captured.
    version = "v3" if transfers else "v2"
    projects.ingest(app, "launch", {"entries": [{
        "at": "2026-11-06T10:00:00Z",
        "record": dict(item="art", context="rev-6", source="artist", values={"version": version}, option=None),
    }]})
    assert len(app.brief("2026-11-06Z").projects[0]["duties"]) == tags
    assert len(app.brief(WHEN).projects[0]["duties"]) == 1 + tags
    with projects.account(app, "launch") as (session, _):
        assert not any(session.audit().values())


def test_conversion_preserves_source_and_checks_both_receipts(app):
    bundle = load("carry")
    sha = digest(bundle)
    with pytest.raises(WriteError, match="unverified_archive"):
        projects.restore(app, bundle, "bad", from_dev2=True)
    convert_dev2(app.conn, bundle["native"], bundle["native_sha256"], "launch")
    assert digest(bundle) == sha
    bundle["native_sha256"] = "bad"
    with pytest.raises(WriteError, match="unverified_dev2_archive"):
        projects.restore(app, bundle, digest(bundle), from_dev2=True)
    assert not app.projects() and not app.ledger.revisions("restore_dev2")


@pytest.mark.parametrize("corruption", ["period", "rule", "admission"])
def test_dev2_never_repairs_unrelated_differences(app, corruption):
    archive = load("handover" if corruption == "period" else "carry")["native"]
    rows = archive["tables"]["assertions"]
    if corruption == "period":
        row = next(r for r in rows if r[1] == "@attedra/2")
        body = parse_json_text(row[3])
        periods = unpack(body["periods"])
        periods["chains"][0]["begin"]["at"] -= 1
        row[3] = to_json_text(dict(body, periods=pack(periods)))
    elif corruption == "rule":
        row = next(r for r in rows if r[0] == "rule2" and r[1].startswith("@attedra/expect/"))
        row[3] = row[3].replace("attachment", "other")
    else:
        row = next(r for r in rows if r[0] == "art" and r[8])
        row[3] = '{"version":"unexpected"}'
    with pytest.raises(WriteError, match="unverified_dev2_archive"):
        convert_dev2(app.conn, archive, native_digest(archive), "launch")


def test_legacy_project_audited_once_before_sync(app, monkeypatch):
    original = load("launch")
    projects.restore(app, original, digest(original))
    app.conn.execute("UPDATE ledger.projects SET reader_profile=NULL")
    from attedra_ref.native import NativeSession
    rebuild = NativeSession.rebuild_indexes
    calls = []

    def check(session):
        calls.append(1)
        return rebuild(session)

    monkeypatch.setattr(NativeSession, "rebuild_indexes", check)
    assert app.brief(WHEN).projects
    assert app.brief(WHEN).projects
    assert calls == [1]
    assert len(app.ledger.revisions("project_upgrade")) == 1
    assert projects.archive(app, "launch")[1] == digest(original)
    app.conn.execute("UPDATE ledger.projects SET reader_profile='future'")
    with pytest.raises(WriteError, match="unsupported_project_profile"):
        app.study("launch")


def test_incompatible_project_stays_unpromoted(app, monkeypatch):
    original = load("launch")
    projects.restore(app, original, digest(original))
    app.conn.execute("UPDATE ledger.projects SET reader_profile=NULL")

    def refuse(_):
        raise WriteError("admission_unverified")

    monkeypatch.setattr(projects.NativeSession, "rebuild_indexes", refuse)
    brief = app.brief(WHEN)
    assert not brief.projects and "--from-dev2" in brief.notices[0]
    assert app.conn.execute("SELECT reader_profile FROM ledger.projects").fetchone() == (None,)
    assert not app.ledger.revisions("project_upgrade")
    assert app.conn.execute("SELECT current_schema()").fetchone()[0] == app.projector.schema
