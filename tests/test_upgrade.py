"""Legacy projection audits and schema ownership in a disposable PostgreSQL database."""
import pytest
from test_rebuild import _seed, snapshot

from tend.app import App
from tend.projector import PROJECTION_PROFILE, RebuildFailed


def _legacy(app, *, drift=False, profile=None):
    assert app.ledger.meta("projection_profile") == PROJECTION_PROFILE
    cid = _seed(app)
    if profile is None:
        app.ledger._q("DELETE FROM ledger.meta WHERE key = 'projection_profile'")
    else:
        app.ledger.set_meta("projection_profile", profile)
    if drift:
        # Remove a maintained act, leaving the issuing evidence and ledger intact.
        assert app.ledger._q("""DELETE FROM proj_1.assertions WHERE "values" ->> '@action' = 'begin'
                                RETURNING item_id""")
    return cid


def _exists(app, schema):
    return bool(app.ledger._q("SELECT 1 FROM pg_namespace WHERE nspname=%s", (schema,)))


@pytest.mark.parametrize("profile", [None, "attedra-base/0.2.0"])
def test_legacy_clean_is_audited_once_in_place(app, monkeypatch, profile):
    _legacy(app, profile=profile)
    before = snapshot(app)
    other = App(app.cfg)
    try:
        assert other.projector.schema == "proj_1"
        assert other.ledger.meta("projection_profile") == PROJECTION_PROFILE
        audit, = other.ledger.revisions("projection_upgrade")
        assert audit["detail"]["differences"] == 0
        assert audit["detail"]["previous_profile"] == profile
        assert snapshot(other) == before
        monkeypatch.setattr(other.projector, "_differences", lambda: pytest.fail("repeated audit"))
        other.projector.initialise()
    finally:
        other.close()


@pytest.mark.parametrize("profile", [None, "attedra-base/0.2.0"])
def test_legacy_drift_rebuilt_once_without_removing_original_store(app, profile):
    cid = _legacy(app, drift=True, profile=profile)
    other = App(app.cfg)
    try:
        assert other.projector.schema == "proj_2"
        assert other.ledger.meta("legacy_projection_schema") == "proj_1"
        assert other.ledger.meta("projection_profile") == PROJECTION_PROFILE
        assert other.ledger.revisions("projection_upgrade")[0]["detail"]["differences"] > 0
        assert other.projector._differences() == []
        assert cid in other.projector.open_now()
        other.projector.rebuild()
        assert not _exists(other, "proj_2")
        assert _exists(other, "proj_1")
        assert not other.ledger._q("""SELECT 1 FROM proj_1.assertions WHERE "values" ->> '@action' = 'begin'""")
    finally:
        other.close()


@pytest.mark.parametrize("profile", [None, "attedra-base/0.2.0"])
def test_failed_legacy_replay_rolls_back_ddl_ledger_and_profile(app, monkeypatch, profile):
    cid = _legacy(app, drift=True, profile=profile)
    before = snapshot(app)

    def fail(mid):
        app.ledger.drop_claim(cid, "projector", "would otherwise commit")
        raise ValueError("bad legacy record")

    monkeypatch.setattr(app.projector, "project_message", fail)
    with pytest.raises(RebuildFailed, match="bad legacy record"):
        app.projector.initialise()
    assert app.ledger.meta("projection_profile") == profile
    assert app.ledger.meta("legacy_projection_schema") is None
    assert app.ledger.claim(cid).status == "active"
    assert not app.projector.quarantined()
    assert app.ledger._q("SELECT current_schema()") == [("proj_1",)]
    assert not _exists(app, "proj_2")
    assert snapshot(app) == before


@pytest.mark.parametrize("profile", [None, "attedra-base/0.2.0"])
def test_legacy_reserved_id_stops_upgrade_before_audit(app, monkeypatch, profile):
    _legacy(app, profile=profile)
    app.ledger._q("INSERT INTO proj_1.items (id, kind) VALUES ('thread:mail:a->b', 'thread')")
    before = snapshot(app)
    monkeypatch.setattr(app.projector, "_differences", lambda: pytest.fail("audited ambiguous IDs"))
    with pytest.raises(RebuildFailed, match="Invalid legacy base ID 'thread:mail:a->b'"):
        app.projector.initialise()
    assert app.ledger.meta("projection_profile") == profile
    assert app.ledger.meta("projection_schema") == "proj_1"
    assert not app.ledger.revisions("projection_upgrade")
    assert not app.projector.quarantined()
    assert snapshot(app) == before


def test_incomplete_audit_does_not_promote_store(app, monkeypatch):
    _legacy(app)
    monkeypatch.setattr(app.session, "read", lambda *_: {"differences": [], "unverified": ["unknown"]})
    with pytest.raises(RebuildFailed, match="verify"):
        app.projector.initialise()
    assert app.ledger.meta("projection_profile") is None


@pytest.mark.parametrize(("key", "value"), [
    ("projection_profile", "future"),
    ("projection_schema", 'proj_1", "public'),
    ("projection_schema", "proj_12345678"),
])
def test_unknown_profile_and_invalid_schema_fail_closed(app, key, value):
    app.ledger.set_meta(key, value)
    with pytest.raises(RebuildFailed):
        app.projector.initialise()
    assert _exists(app, "proj_1")


def test_foreign_numeric_schema_cannot_become_a_projection(app):
    app.ledger._q("CREATE SCHEMA proj_9")
    app.ledger.set_meta("projection_schema", "proj_9")
    with pytest.raises(RebuildFailed, match="Not a Tend projection"):
        app.projector.initialise()
    assert app.ledger._q("SELECT current_schema()") == [("proj_1",)]


def test_install_and_rebuild_skip_unrelated_schemas_and_preserve_dependants(app):
    q = app.ledger._q
    q("DELETE FROM ledger.meta")
    q("CREATE SCHEMA proj_3")
    q("CREATE SCHEMA proj_external")
    q("CREATE TABLE proj_3.important (n integer)")
    q("INSERT INTO proj_3.important VALUES (42)")
    app.projector.initialise()
    assert app.projector.schema == "proj_2"
    q("CREATE VIEW proj_external.v AS SELECT * FROM proj_2.items")
    assert app.projector.rebuild() == "proj_4"
    assert q("SELECT * FROM proj_3.important") == [(42,)]
    assert q("SELECT 1 FROM proj_external.v LIMIT 1")
    assert _exists(app, "proj_1")
    assert app.ledger.revisions("projection_retained")


def test_bad_timestamp_can_be_quarantined_before_replay_sort(app):
    _seed(app)
    app.ledger._q("UPDATE ledger.messages SET sent_at='2026-11-10+01:78'")
    app.projector.rebuild()
    assert list(app.projector.quarantined()) == ["ev:gmail:m1"]
    assert app.projector.open_now() == {}
