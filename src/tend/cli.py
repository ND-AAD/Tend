"""Tend's local owner CLI. Only mail, garden and nightly use a model."""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from attedra_ref import adapter
from attedra_ref.agent_protocol import public
from attedra_ref.errors import WriteError
from attedra_ref.values import parse_json_text, to_json_text

from . import gardener, ingest_github, instants, llm, projects, wire
from .app import App
from .config import Config
from .projector import RebuildFailed
from .study import tick


def _now() -> str:
    return instants.from_datetime(datetime.now(timezone.utc).astimezone())


def parser():
    p = argparse.ArgumentParser(prog="tend", description=__doc__)
    p.add_argument("--config", default="config.toml")
    cmds = p.add_subparsers(dest="command", required=True)

    def command(name, help, *args, project=False):
        sub = cmds.add_parser(name, help=help, description=help)
        for arg in args:
            sub.add_argument(arg)
        if project:
            sub.add_argument("--project", required=project is True, help="named native account")
        return sub

    command("init", "Initialize or check the owner ledger")
    command("github", "Record a GitHub event", "event", "file")
    command("mail", "Extract a message", "file")
    command("release", "Release expired mail holds").add_argument("now", nargs="?")
    command("garden", "Review potential identity merges")
    command("nightly", "Recheck identities and rebuild as needed")
    command("rebuild", "Replay the ledger, including records set aside")
    command("snooze", "Ignore a request until an instant", "claim", "until")
    command("withdraw", "Withdraw a personal request", "claim")
    b = command("brief", "Show commitments and outstanding project decisions")
    b.add_argument("cutoff", nargs="?", default="now")
    b.add_argument("--json", action="store_true", help="include exact citations")
    command("projects", "List native accounts")
    command("items", "List active Tend items for tracking")
    command("import", "Add trusted project records or track Tend items", "file", project=True)
    command("exact", "Resolve a JSON assertion reference", "ref", project="optional")
    command("audit", "Check maintained transitions or native receipts", project="optional")
    command("reindex", "Rebuild native acceleration data, then audit it", project=True)
    deps = command("dependencies", "Find historical references matching any supplied key", project=True)
    for key in ["item", "option", "property", "ref", "at"]:
        deps.add_argument("--" + key)
    command("history", "Read the latest recorded project periods", project=True)
    command("export", "Create a new private project archive and print its checksum", "file", project=True)
    restore = command("restore", "Restore a verified project to an unused account", "file", "sha256")
    restore.add_argument("--from-dev2", action="store_true",
                         help="Convert verified dev2 carry tags and conflict handovers on a fresh copy")
    for name in ("ask", "report", "compare"):
        q = command(
            name,
            {
                "ask": "Ask a local question",
                "report": "Inspect conflicts with proofs",
                "compare": "Compare the base against another design",
            }[name],
            project=True if name == "compare" else "optional",
        )
        q.add_argument("--at", default="now", help="inclusive Attedra cutoff with UTC offset")
        if name != "compare":
            q.add_argument("--participant", help="limit evidence to recorded distribution")
        if name == "ask":
            q.add_argument("question", nargs="+")
            q.add_argument("--json", action="store_true")
            q.add_argument("--guided", action="store_true", help="Index the authorized frame for focused reads")
            q.add_argument("--inbox", help="local SQLite review file")
            q.add_argument("--request-key")
        else:
            modes = q.add_mutually_exclusive_group(required=name == "compare")
            modes.add_argument("--option")
            modes.add_argument("--preview", nargs="+", metavar="OPTION")
            modes.add_argument("--design", choices=["base", "governing", "directed"])
            q.add_argument("--item", action="append")
            q.add_argument("--property")
            q.add_argument("--method", choices=["queue", "sql"], default="queue")
    for name, help, args in (
        ("review", "Review an option's full difference", ("option",)),
        ("direct", "Record your decision on an exact reviewed difference", ("option", "digest")),
        ("cancel", "Withdraw support from a decision", ("digest",)),
        ("release-duty", "Release one requirement by its decision and 1-based number", ("digest",)),
    ):
        q = command(name, help, *args, project=True)
        q.add_argument("--at", required=True, help="effective instant with UTC offset")
        if name == "release-duty":
            q.add_argument("duty", type=int)
    return p


def _load(path):
    return parse_json_text(Path(path).read_text(encoding="utf8"))


def run(app, a):
    cmd, cfg = a.command, app.cfg
    if cmd == "init":
        return app.ledger.meta("projection_schema")
    if cmd == "github":
        payload = json.loads(Path(a.file).read_text(encoding="utf8"))
        return ingest_github.ingest(a.event, payload, cfg, app.ledger, app.projector)
    if cmd == "mail":
        ing = app.mail(
            llm.ClaudeExtractor(cfg.extractor_model, cfg.effort),
            llm.ClaudeResolver(cfg.extractor_model, cfg.effort),
        )
        return ing.ingest(_load(a.file)).__dict__
    if cmd == "release":
        return app.mail(None, None).release_holds(a.now or _now())
    if cmd in ("garden", "nightly"):
        if cmd == "nightly":
            ing = app.mail(None, llm.ClaudeResolver(cfg.extractor_model, cfg.effort))
            print("released:", ing.release_holds(_now()))
            print("corrected:", ing.review())
        judge = llm.ClaudeJudge(cfg.gardener_model, cfg.effort)
        for s, b, why in gardener.run(app.ledger, cfg, app.projector, judge):
            print(f"merged {b} into {s}: {why}")
        print("rebuilt:", app.projector.refresh())
        return f"best readings outstanding: {sum(gardener.doubt(app.ledger).values())}"
    if cmd == "rebuild":
        with app.projector.exclusive():
            print("retrying:", app.projector.release_quarantine())
            return app.projector.rebuild("owner", "requested from the command line")
    if cmd == "brief":
        b = app.brief(a.cutoff)
        return b.as_dict() if a.json else b.render()
    if cmd in ("snooze", "withdraw"):
        return app.owner_act(cmd, a.claim, _now(), until=getattr(a, "until", None))
    if cmd == "items":
        with app.projector.exclusive():
            return [{k: item[k] for k in ("id", "label", "kind")} for item in app.ledger.active_items()]
    if cmd == "projects":
        return app.projects()
    if cmd == "import":
        return projects.ingest(app, a.project, _load(a.file))
    if cmd == "restore":
        return projects.restore(app, _load(a.file), a.sha256, from_dev2=a.from_dev2)
    if cmd == "export":
        data, checksum = projects.archive(app, a.project)
        with os.fdopen(os.open(a.file, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w") as f:
            f.write(to_json_text(data))
        return checksum
    if cmd in ("review", "direct"):
        return projects.review(app, a.project, a.option, a.at, approve_digest=getattr(a, "digest", None))
    if cmd in ("cancel", "release-duty"):
        return projects.change_decision(app, a.project, a.digest, a.at, duty=getattr(a, "duty", None))
    if cmd in ("exact", "history", "audit", "dependencies", "reindex"):
        if cmd == "exact":
            ref = adapter.from_native_ref(parse_json_text(a.ref))
        if not a.project:
            with app.projector.exclusive():
                app.projector.refresh()
                if cmd == "exact":
                    return wire.resolve(app.session, ref)
                return app.session.read("transition_check", {"frame": {"scope": "scope:owner"}})
        with projects.account(app, a.project) as (s, settings):
            if cmd == "audit":
                return s.audit()
            if cmd == "reindex":
                return public(s.rebuild_indexes())
            _, notices = projects.sync(app, a.project, s, settings)
            if cmd == "dependencies":
                query = {k: getattr(a, k) for k in ("item", "property", "option")}
                if a.at:
                    query["at"] = tick(a.at, cutoff=True)
                if a.ref:
                    query["reference"] = adapter.quad(adapter.from_native_ref(parse_json_text(a.ref)))
                return public({"candidates": s.dependencies(**query), "notices": notices})
            if cmd == "history":
                return public(s.recorded_history(a.project))
            record = s.record(adapter.quad(ref))
            if "support" in ref or ("property" in ref and ref["property"] not in (record["values"] or {})):
                raise WriteError("unresolved_selector")
            return record
    if cmd == "ask":
        result = app.ask(
            " ".join(a.question),
            project=a.project,
            cutoff=a.at,
            participant=a.participant,
            inbox=a.inbox,
            request_key=a.request_key,
            guided=a.guided,
        )
        if a.json:
            return result
        lines = [result["answer"]]
        lines.extend("Note: " + n for n in result.get("notices", []))
        if "receipt" in result:
            lines.append("Review inbox receipt " + result["receipt"])
        return "\n".join(lines)
    study = app.study(a.project, a.at)
    frame = {"mode": a.design or "base"}
    if a.option:
        frame = dict(mode="option", option=a.option)
    if a.preview:
        frame = dict(mode="preview", members=a.preview)
    filters = dict(method=a.method, items=a.item, property=a.property)
    if cmd == "compare":
        return study.compare({"mode": "base"}, frame, **filters)
    return study.report(**frame, participant=a.participant, **filters)


def main(argv: list[str] | None = None) -> None:
    p = parser()
    a = p.parse_args(argv)
    try:
        app = App(Config.load(a.config))
        try:
            result = run(app, a)
            if isinstance(result, str):
                print("".join(c if c.isprintable() or c == "\n" else " " for c in result))
            else:
                print(to_json_text(result))
            if a.command == "audit" and (result.get("differences") or result.get("unverified")):
                raise SystemExit(1)
        finally:
            app.close()
    except (WriteError, RebuildFailed, ValueError, OSError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
