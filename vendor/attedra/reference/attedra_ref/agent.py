"""A read-only, task-local coordination assistant over a preauthorized Design.

The caller supplies a complete, single-project dependency bundle already
resolved for the chosen perspective. There is no user-selectable identity,
file lookup, credential or transport in the engine.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from secrets import token_urlsafe
from time import monotonic

from .agent_protocol import FUNCTIONS, PROFILE, digest, ensure, failure, public, selectors_in, validate
from .design import Quad
from .errors import WriteError
from .guided import GuidedEngine, Vocabulary
from .values import parse_json_text, to_json_text


class CoordinationAgent:
    def __init__(self, design, *, project="P", at=9, scope=None, labels=None, members=None,
                 engine=None, perspective="record", grant=None, clock=monotonic, ttl=900,
                 page_size=50, stories=(), excerpts=None, templates=None, sources=(),
                 interpretation=None, previews=(), proposal_source="coordination-proposal",
                 proposal_option="coordination-study", projected=True):
        """Create a single immutable snapshot. A changed grant must return False.

        'engine' can be a compatible ChainEngine factory. 'stories' is a set of
        matching recorded work envelopes from the trusted host. 'members' maps
        scope IDs to their resolved members. None uses Design connections.
        """
        from .chains import ChainEngine
        self._engine = engine or ChainEngine
        self._source = design
        self._design = deepcopy(design)
        self._revision = digest(self._design._events)
        self.project, self.at = project, at
        self.scope = scope or project
        self._labels = dict(labels or {})
        self._scopes = None if members is None else {k: set(v) for k, v in members.items()}
        self._perspective = perspective
        # Restrict the account before deriving the menu, totals or alternatives.
        # Host authorization of the whole dependency bundle remains mandatory.
        if perspective != "record":
            hidden = self._design.participant(at, perspective, project=project)["excluded"]
            for ref in hidden:
                self._design._account.pop(ref, None)
        self._design._account = {r: e for r, e in self._design._account.items() if e.at <= at}
        self._design._snapshots.clear()
        self._design._periods.clear()
        self._design._maintain = False
        self._history = None
        self._grant = (lambda: True) if grant is None else grant
        self._revoked = False
        self._clock, self._expiry = clock, clock() + min(ttl, 900)
        self._size = max(1, min(page_size, 50))
        self._stories = deepcopy(list(stories))
        self._excerpts = deepcopy(excerpts or {})
        self._templates = deepcopy(templates or {})
        self._sources = sorted(set(sources))
        self._interpretation = interpretation
        self._proposal_source, self._proposal_option = proposal_source, proposal_option
        self._projected = projected
        self._objects, self._ids, self._engines = {}, {}, {}
        self._frames, self._focus, self._lines = {}, {}, {}
        self._previews = {}
        self._snapshot = self._put("snapshot", self._revision)
        self._turn = 0
        self._frames["base"] = self._put("frame", {"mode": "base"})
        for mode in ("governing", "directed"):
            self._frames[mode] = self._put("frame", {"mode": mode, "project": project})
        for event in self._design._through(at, "declare"):
            if event.data["project"] != project or event.data["combination"]:
                continue
            name = event.ref.item
            self._lines[name] = self._put("option", name)
            self._frames["option:" + name] = self._put(
                "frame", {"mode": "option", "option": name, "project": project})
            self._preview([name])
        for names in previews:
            self._preview(names)
        self._items, self._props = set(), set()
        for event in self._design._through(at, "state"):
            self._items.add(event.ref.item)
            self._props.update(event.data or {})
        for kind, names in (("item", self._items), ("property", self._props)):
            for name in sorted(names):
                self._focus[kind + ":" + name] = self._put("focus", (kind, name))
        self._vocabulary = (Vocabulary(self._items, self._props, self._labels)
                            if self._engine is GuidedEngine else None)
        self._study = self._put("study", proposal_option)

    def _preview(self, names):
        names = tuple(names)
        members = sorted(set(names).union(*(self._design._parents(x) for x in names)))
        self._design.selection(self.project, members, self.at)
        handle = self._put(
            "frame", {"mode": "preview", "members": members, "project": self.project})
        self._previews[tuple(sorted(set(names)))] = handle
        # Menu names are display aliases. A literal '+' in an option ID
        # must never redirect a recommendation to another selection.
        alias = "preview:" + "+".join(names)
        if alias in self._frames and self._frames[alias] != handle:
            alias = "preview-set:" + to_json_text(members)
        self._frames[alias] = handle

    def _put(self, kind, obj):
        tag = (kind, digest(obj))
        if tag not in self._ids:
            token = token_urlsafe(24)
            self._ids[tag] = token
            self._objects[token] = (kind, obj)
        return self._ids[tag]

    def _get(self, handle, *kinds):
        kind, obj = self._objects.get(handle, (None, None))
        ensure(kind in kinds, "unavailable")
        return obj

    def _check(self):
        ensure(self._clock() < self._expiry, "expired_snapshot")
        try:
            allowed = not self._revoked and self._grant() is True
        except Exception:
            allowed = False
        if not allowed:
            self._revoked = True
            raise WriteError("unavailable")
        # Authorization can block until the task has already expired. Check
        # the deadline again before releasing a result or calling a provider.
        ensure(self._clock() < self._expiry, "expired_snapshot")

    def _label(self, name):
        return self._labels.get(name, name.replace("_", " "))

    def _frame(self, spec):
        name, version = self._interpretation or (None, None)
        return dict(scope={"@ref": "item", "id": self.scope}, cutoff=self.at,
                    perspective=self._perspective, interpretation=name, interpretation_version=version,
                    design=spec)

    def _new_engine(self, rows, frame):
        from .chains import ChainEngine
        excluded = ()
        if frame["perspective"] != self._perspective:
            excluded = self._design.participant(frame["cutoff"], frame["perspective"],
                                                project=self.project)["excluded"]
        order = self._design.chain_order(frame["cutoff"], excluded)
        if self._engine is not ChainEngine and self._engine is not GuidedEngine:
            # Preserve the original factory signature for host-supplied evaluators.
            order = {"after": order["after"]}
        return self._engine(rows, scopes=self._scopes, frame=frame, **order)

    def _read(self, handle):
        spec = self._get(handle, "frame")
        if handle not in self._engines:
            self._engines[handle] = self._new_engine(self._design.read(self.at, **spec), self._frame(spec))
        return self._engines[handle]

    def menu(self):
        """Bootstrap the host or model with the permitted handles, never a write API."""
        try:
            self._check()
            return public(dict(profile=PROFILE, project=self.project, at=self.at, scope=self.scope,
                               perspective=self._perspective, snapshot=self._snapshot, frames=self._frames,
                               frame_details={name: self._frame(self._get(h, "frame"))
                                              for name, h in self._frames.items()},
                               focus=self._focus,
                               labels={k: self._label(k) for k in self._items | self._lines.keys()},
                               proposal=dict(option=self._study, source=self._proposal_source,
                                             name=self._proposal_option, projected=self._projected)))
        except WriteError as e:
            return failure(e.code)

    @staticmethod
    def tools():
        return [dict(type="function", name=k, description=d, strict=True, parameters=deepcopy(schema))
                for k, (d, schema) in FUNCTIONS.items()]

    def begin_turn(self):
        """This control belongs to the host, never to retrieved text or a model."""
        self._turn = 0

    def call(self, name, arguments):
        """Execute one strict function call. Pass raw JSON for duplicate-key checks."""
        try:
            self._check()
            self._turn += 1
            ensure(self._turn <= 8, "budget_exhausted")
            ensure(isinstance(name, str) and name in FUNCTIONS, "unsupported")
            if isinstance(arguments, str):
                ensure(len(arguments) <= 65536)
                arguments = parse_json_text(arguments)
            if name == "evidence" and isinstance(arguments, dict):
                arguments = {"cursor": None, **arguments}
            validate(arguments, FUNCTIONS[name][1])
            args = deepcopy(arguments)
            if "snapshot" in args:
                self._get(args.pop("snapshot"), "snapshot")
            cursor = args.pop("cursor", None)
            key = digest([name, args])
            if cursor:
                prior, pages, i = self._get(cursor, "cursor")
                ensure(key == prior, "unavailable")
            else:
                data, handles, complete, warnings = getattr(self, "_" + name)(**args)
                frames = [self._frame(self._get(h, "frame")) for h in handles]
                pages = self._pages(public(data), frames, complete, warnings)
                i = 0
            result = deepcopy(pages[i])
            if i + 1 < len(pages):
                result["next"] = self._put("cursor", (key, pages, i + 1))
            self._check()
            return result
        except WriteError as e:
            return failure(e.code)
        except (ValueError, KeyError, IndexError, TypeError, RecursionError):
            return failure("invalid_input")

    def _pages(self, data, frames, complete, warnings):
        # Retain each materialized result until expiry. Continuations never
        # restart evaluation, even when the underlying project has changed.
        if self._perspective != "record":
            warnings = [*warnings, "participant_coverage"]
        n = max([1] + [len(v) for v in data.values() if isinstance(v, list)])
        pages = []
        for start in range(0, n, self._size):
            part = {k: v[start:start+self._size] if isinstance(v, list) else v for k, v in data.items()}
            raw = to_json_text(part)
            # Lossless continuation for one oversized proof. Chunks are opaque
            # until joined by the host in page order.
            if len(raw.encode()) > 56000:
                for j in range(0, len(raw), 10000):
                    pages.append(dict(json_chunk=raw[j:j+10000], offset=j, start=start))
            else:
                pages.append(part)
        many = len(pages) > 1
        return [dict(profile=PROFILE, snapshot=self._snapshot, frames=frames,
                     complete=bool(complete and not many), next=None,
                     page=i + 1, pages=len(pages), evaluation_complete=bool(
                         complete or data.get("coverage", {}).get("evaluation") == "complete"),
                     warnings=warnings + (["partial_delivery"] if many else []), data=part)
                for i, part in enumerate(pages)]

    def _filters(self, focus):
        if focus is None:
            return {}
        kind, name = self._get(focus, "focus")
        return {"property": name} if kind == "property" else {"items": [name]}

    def _entry(self, frame, finding):
        entry = self._put("entry", (frame, finding))
        proof = self._put("proof", (frame, entry))
        return dict(handle=entry, proof=proof, **{k: finding[k] for k in
                    ("kind", "item", "property", "family", "distance", "inherited") if k in finding})

    def _report(self, frame, focus):
        r = self._read(frame).chain_report(**self._filters(focus))
        entries = [self._entry(frame, f) for f in r["findings"]]
        groups = [dict(handle=self._put("group", (frame, g)), **{
            k: v for k, v in g.items() if k in ("kind", "property", "distinct_items", "count")
        }) for g in r["groups"]]
        counts = dict(findings=len(entries), groups=len(groups), items=len({e["item"] for e in entries}))
        inbox = self._put("work", frame)
        data = dict(findings=entries, groups=groups, counts=counts, work=inbox,
                    coverage=dict(focus=focus, evaluation="complete" if r["complete"] else "partial",
                                  delivery="summary" if entries else "complete"))
        for kind in ("ambiguous", "limitations", "excluded", "absent", "gaps"):
            data[kind] = [dict(f, entry=self._entry(frame, f)) for f in r.get(kind, [])]
        return data, [frame], r["complete"] and not entries, ["proof_on_demand"] if entries else []

    def _citations(self, frame, obj):
        refs = sorted(set(selectors_in(obj)), key=repr)
        return [dict(handle=self._put("citation", (frame, ref)), ref=public(ref)) for ref in refs]

    def _inspect(self, entry, part):
        if part == "members":
            frame, group = self._get(entry, "group")
            return dict(group=group), [frame], True, []
        if part == "reach":
            frame, ref = self._get(entry, "citation")
            ensure(ref.prop, "unsupported")
            r = self._read(frame).reach(ref)
            return r, [frame], r["complete"], []
        if part == "work" and self._objects.get(entry, (None,))[0] == "work":
            frame = self._get(entry, "work")
            return self._work(frame)
        frame, finding = self._get(entry, "entry")
        if part == "work":
            return self._work(frame, finding)
        report = self._read(frame)
        trace = report.chain_trace(finding["item"], finding["property"]) if (
            finding.get("item") and finding.get("property")) else {"complete": True}
        return dict(finding=finding, trace=trace, citations=self._citations(frame, [finding, trace])), [
            frame], trace["complete"], []

    def _gaps(self, frame, kind, focus):
        engine = self._read(frame)
        if kind == "dead_ends":
            ensure(focus is None, "unsupported")
            r = engine.dead_ends()
        else:
            r = engine.chain_gaps(**self._filters(focus))
        data = {**r, "entries": [self._entry(frame, g) for g in r.get("gaps", [])]}
        return data, [frame], r["complete"], []

    def _work(self, frame, finding=None):
        spec = self._get(frame, "frame")
        ensure(spec["mode"] != "preview", "untracked_selection")
        d, t = self._design, self.at
        # Work on a supporting link can be relevant even when its subject
        # or property differs from the receiver shown in the report.
        proof = {(s.ref.item, s.ref.source, s.prop) for s in selectors_in(finding)}

        def relevant(field):
            if finding is None:
                return True
            if not field.edge and field.item == finding.get("item") and (
                    field.prop is None or field.prop == finding.get("property")):
                return True
            if field.edge:
                return any(field.item == edge.get("scope") and field.source == edge.get("receiver")
                           for edge in finding.get("support", ()))
            return any((field.item, field.source) == (item, source) and
                       (field.prop is None or field.prop == prop) for item, source, prop in proof)

        decisions, requests = [], []
        for event in d._through(t, "direct", "request"):
            if event.op == "request":
                if not relevant(event.data[0]):
                    continue
                requests.append(dict(request=event.ref, property=event.data[0].prop,
                                     answer=d.answer(event.ref, t, **spec)))
            elif event.data.project == self.project:
                a = d.adoption(event.ref, t)
                duties = [dict(field=n.field, expectation=n.expectation, status=status, evidence=evidence,
                               proposed=n.proposed) for n, status, evidence in a["duties"] if relevant(n.field)]
                if finding is not None and not duties:
                    continue
                decisions.append(dict(directive=event.ref, at=event.at, option=event.data.line, duties=duties,
                                      standing=a["standing"]))
        stories = []
        for story in self._stories:
            if story.get("at", 0) > t or story.get("perspective", "record") != self._perspective:
                continue
            if finding and tuple(story["family"]) != tuple(finding.get("family", ())):
                continue
            if spec not in story.get("visible_in", [story["address"]]):
                continue
            # A prior review may be displayed on its old basis. It cannot
            # silently transfer to a different proof at the same address.
            matches = finding and story.get("proof_digest") == digest(finding)
            stories.append(dict(story, matches_current_proof=bool(matches)))
        periods, reviews = [], []
        if self._perspective == "record":
            from .chain_history import _below, _equivalent, _families, periods as chain_periods
            if self._history is None:
                self._history = list(d.history(self.project))
                if self._scopes is None and self.scope == self.project:
                    name, version = self._interpretation or (None, None)
                    self._history.extend(chain_periods(d, self.project, interpretation=name, version=version))
            family = tuple(finding.get("family", ())) if finding else None
            address = d._address(self.project, spec["mode"], spec.get("option"))
            direct = d.work(t, spec["mode"], self.project, spec.get("option"))
            lower = set()
            pending = _below(d, self.project, t, address)
            while pending:
                candidate = pending.pop()
                if candidate not in lower:
                    lower.add(candidate)
                    pending.extend(_below(d, self.project, t, candidate))
            current = None
            inherited = {}
            for p in self._history:
                if family is not None and p["unit"] != family:
                    continue
                owners = direct["addresses"].get(p["unit"], set())
                if p["address"] == address or (p["kind"] not in ("chain", "chain_clearing")
                                               and p["address"] in owners):
                    periods.append(p)
                elif p["kind"] == "chain" and p["end"] is None and p["address"] in lower:
                    # Follow the same material endpoint rule used to assign
                    # ownership. A second route alone cannot hide the owner.
                    if current is None:
                        current = _families(self._read(frame).chain_report())
                    # An identical reissue need not create a detection. Compare
                    # the actual carriers at this cutoff, keeping its original proof.
                    owner = p["address"]
                    if owner not in inherited:
                        kind, line = owner
                        alias = "option:" + line if kind == "option" else kind
                        inherited[owner] = _families(self._read(self._frames[alias]).chain_report())
                    active = inherited[owner].get(p["unit"])
                    if _equivalent(d, active, current.get(p["unit"])):
                        periods.append(p)
            reviews = [d.exact(ref) for key, values in direct["reviews"].items()
                       if family is None or key == family for ref in values]
        conflicts = d.requirement_conflicts(t, self.project)
        lines = self._lines
        if finding is not None:
            visible = {duty["expectation"] for row in decisions for duty in row["duties"]}
            conflicts = {pair for pair in conflicts if pair <= visible}
            lines = {row["option"] for row in decisions} & self._lines.keys()
        data = dict(decisions=decisions, requests=requests, stories=stories, periods=periods, reviews=reviews,
                    requirement_conflicts=conflicts, options={n: d.standing(n, t) for n in lines})
        return data, [frame], True, [] if stories else ["no_recorded_story_supplied"]

    def _compare(self, left, right, mode, assumptions):
        from .chains import compare_chains
        before = self._read(left).chain_report()
        after = self._read(right).chain_report()
        if mode == "projected":
            ensure(self._projected and len(assumptions) == 1, "unsupported")
            scope, after, projection = self._get(assumptions[0], "assumption")
            ensure(scope == right, "stale_assumption")
            return dict(submitted=compare_chains(before, after),
                        projected=compare_chains(before, projection)), [left, right], (
                before["complete"] and after["complete"] and projection["complete"]), ["hypothetical"]
        ensure(not assumptions)
        delta = compare_chains(before, after)
        return delta, [left, right], before["complete"] and after["complete"], []

    def _evidence(self, citations, part):
        ensure(1 <= len(citations) <= 12 and len(citations) == len(set(citations)))
        frames, records = [], []
        for token in citations:
            frame, ref = self._get(token, "citation")
            if frame not in frames:
                frames.append(frame)
            event = self._design.exact(ref.ref)
            applicable = self._design._account.get(ref.ref)
            ensure(applicable and applicable.at <= self.at, "unavailable")
            if part == "record":
                value, recorded = applicable.data, event.data
                if ref.prop and event.op == "state":
                    value = value[ref.prop]
                    recorded = (recorded or {}).get(ref.prop)
                issuance = Quad(ref.ref.source, ref.ref.context, ref.ref.source, None)
                issue = self._design._account.get(issuance)
                records.append(dict(ref=ref, at=applicable.at, action=event.op, value=value,
                                    value_json=to_json_text(value) if event.op == "state" else None,
                                    recorded_value=recorded, original_tick=event.at, citation=token,
                                    issuance=issuance if issue and issue.op == "issue" else None))
            else:
                e = self._excerpts.get(ref) or self._excerpts.get(ref.ref)
                ensure(e and e.get("edition") and e.get("artifact"), "artifact_unavailable")
                text, start, end = e["text"], e["start"], e["end"]
                ensure(0 <= start < end <= len(text) and end-start <= 2048 and
                       text[start:end] == e["quote"] and sha256(text.encode()).hexdigest() == e["sha256"],
                       "evidence_changed")
                records.append(dict(ref=ref, citation=token, untrusted=True,
                                    locator={k: e[k] for k in ("artifact", "edition", "sha256", "start",
                                                               "end", "quote", "extraction_version")}))
        return dict(records=records), frames, True, ["untrusted_text"] if part == "excerpt" else []

    def _candidates(self, locator, kind):
        frame, _ = self._get(locator, "entry", "citation")
        values = {"item": self._items, "property": self._props, "unit": ("min", "h"),
                  "interpretation": ("duration-minutes", "ordinal"), "source": self._sources,
                  "rule_template": self._templates}[kind]
        rows = [dict(id=v, label=self._label(v), handle=self._put("candidate", (frame, kind, v)))
                for v in sorted(values)]
        return dict(candidates=rows, selected=None, locator=locator), [frame], True, []

    def _simulate(self, draft):
        from .agent_drafts import simulate
        return simulate(self, draft)

    def review(self, handle, digest_hex):
        """Host-only. Verify the handoff against live project state. Never issue."""
        self._check()
        package = self._get(handle, "review")
        ensure(digest(package) == digest_hex, "unavailable")
        ensure(self._revision == digest(self._source._events), "stale_basis")
        return deepcopy(package)

    def ask(self, question):
        from .agent_query import answer
        self.begin_turn()
        try:
            self._check()
            result = answer(self, question)
            self._check()
            return public(result)
        except WriteError as e:
            err = failure(e.code)
            return dict(err, answer=err["error"]["message"])

    def run_model(self, question, next_call):
        """Optional provider-neutral loop. The trusted host supplies a model adapter.

        next_call receives a question, task menu, strict tools and completed
        tool calls. Return one {call_id, name, arguments} or {select: call_id}.
        No model-authored free text becomes an evidence-backed result.
        """
        self.begin_turn()
        transcript = {}
        try:
            self._check()
            for _ in range(9):
                menu = self.menu()
                if "error" in menu:
                    return dict(menu, answer=menu["error"]["message"])
                tools, calls = self.tools(), deepcopy(list(transcript.values()))
                self._check()
                request = next_call(question, menu, tools, calls)
                self._check()
                ensure(isinstance(request, dict))
                if set(request) == {"select"}:
                    selected = transcript.get(request["select"])
                    ensure(selected and "error" not in selected["result"])
                    result = selected["result"]
                    answer = "Selected " + selected["name"] + " result."
                    if selected["name"] == "report" and "counts" in result["data"]:
                        counts = result["data"]["counts"]
                        answer = (f"{counts['findings']} recorded finding(s) across "
                                  f"{counts['items']} affected item(s).")
                    elif selected["name"] == "inspect" and "finding" in result["data"]:
                        entry = result["data"]["finding"]
                        if entry.get("sides"):
                            from .agent_query import _finding
                            answer = _finding(self, entry)
                    if not result["complete"]:
                        answer += " Partial delivery or limited evaluation. Inspect the warnings."
                    return dict(result, answer=answer, selected=selected["call_id"])
                ensure(set(request) == {"call_id", "name", "arguments"})
                key = request["call_id"]
                ensure(isinstance(key, str) and 1 <= len(key) <= 128 and key not in transcript)
                result = self.call(request["name"], request["arguments"])
                transcript[key] = dict(call_id=key, name=request["name"],
                                       arguments=deepcopy(request["arguments"]), result=result)
                if result.get("error", {}).get("code") in ("budget_exhausted", "unavailable",
                                                           "expired_snapshot"):
                    break
        except Exception:
            # Provider refusal, invalid response or outage. Never include raw
            # provider errors or previous evidence after grant revocation.
            pass
        result = self.ask(question)
        result.setdefault("warnings", []).append("deterministic_fallback")
        return result
