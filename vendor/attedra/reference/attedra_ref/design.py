"""Executable §13 decision model, independent of the base PostgreSQL Session.

Inputs have resolved Item IDs and integer event ticks. The admission log
is immutable. Corrections, addressed periods and participant projections
are separate from it. See conformance/OPTIONS.md for boundaries and examples.
"""
from __future__ import annotations

from collections import defaultdict
from copy import copy, deepcopy
from dataclasses import dataclass, replace
from graphlib import CycleError, TopologicalSorter
from itertools import combinations
import json
from typing import NamedTuple

from .errors import WriteError
from .values import canonical, check_numbers, normalize


class Quad(NamedTuple):
    item: str
    context: str
    source: str
    option: str | None


def _issue_key(ref, tick):
    """The same communication issues all subjects and option lines together (§13.1)."""
    return tick, ref.source, ref.context


class Selector(NamedTuple):
    ref: Quad
    prop: str | None = None


class Field(NamedTuple):
    """None is the whole Item. Connections use the pair as item and source."""
    item: str
    source: str
    prop: str | None = None
    edge: bool = False


@dataclass(frozen=True)
class Event:
    ref: Quad
    at: int
    op: str
    data: object
    after: Quad | None = None


@dataclass(frozen=True)
class Position:
    state: str
    value: object
    origins: frozenset[Selector]
    at: int

    def meaning(self):
        return self.state, _typed(self.value)


@dataclass(frozen=True)
class Need:
    field: Field
    proposed: Position
    expectation: Selector  # the supporting directive and unit are kept separately


@dataclass(frozen=True)
class Decision:
    line: str
    named: frozenset[str]
    project: str
    needs: tuple[Need, ...]
    by: dict
    basis: tuple


def _typed(value):
    """Use the base comparator, including its decimal and boolean distinctions.
    Treat an embedded native Assertion reference as a quad at any depth.
    """
    if isinstance(value, dict):
        if value.get("@ref") == "assertion":
            if "option" not in value:
                raise WriteError("missing_option")
            return ("assertion", value.get("item"), value.get("context"), value.get("source"),
                    value["option"], value.get("property"), _typed(value.get("support")))
        if "@ref" not in value:
            return "object", tuple(sorted((key, _typed(v)) for key, v in value.items()))
    if isinstance(value, list):
        return "array", tuple(map(_typed, value))
    return canonical(value)


def _collapse(positions):
    """Retain evidence from every maximal line. Never use a line ID as a vote."""
    groups = {}
    for pos in positions:
        previous = groups.get(pos.meaning())
        if previous:
            pos = Position(pos.state, pos.value, pos.origins | previous.origins, max(pos.at, previous.at))
        groups[pos.meaning()] = pos
    return tuple(sorted(groups.values(), key=lambda p: repr(p.meaning())))


def _require(condition, code):
    if not condition:
        raise WriteError(code)


class Design:
    """A finite history for direct design comparisons. Each operation accepts a Quad."""

    def __init__(self, *, maintain=True):
        self._events = {}
        self._account = {}
        self._lines = {}
        self._issue_links = {}
        self._maintain = maintain
        self._snapshots = {}
        self._periods = {}
        self._corrections = {}
        self._bound_units = {}

    def exact(self, ref):
        _require(ref in self._events, "not_found")
        return deepcopy(self._events[ref])

    def _retry(self, event):
        ref = event.ref
        _require(isinstance(ref, Quad) and type(event.at) is int, "invalid_event")
        _require(all(isinstance(x, str) and x for x in ref[:3]) and
                 (ref.option is None or isinstance(ref.option, str) and ref.option), "invalid_quad")
        old = self._events.get(ref)
        if old is None:
            _require(not any(ref == unit.ref for units in self._bound_units.values()
                             for unit in units.values()), "occupied")
            return False
        same_data = (_typed(old.data) == _typed(event.data) if old.op == event.op == "state"
                     else old.data == event.data)
        if old.op == event.op == "correct":
            same_data = _typed(old.data["values"]) == _typed(event.data["values"]) and same_data
        _require((old.at, old.op, old.after) == (event.at, event.op, event.after) and same_data, "occupied")
        return True

    def _add(self, event):
        if self._retry(event):
            return event.ref
        if event.after is not None:
            self._check_after(event.after, event.at)
        # Finish validation and maintenance in a private account. A failure
        # during reconstruction cannot publish an assertion without its work.
        staged = copy(self)
        staged._events = self._events.copy()
        staged._account = self._account.copy()
        staged._lines = self._lines.copy()
        staged._corrections = self._corrections.copy()
        staged._snapshots = {}
        staged._periods = {}
        staged._insert(event)
        self.__dict__.update(staged.__dict__)
        return event.ref

    def _insert(self, event):
        e = deepcopy(event)
        self._events[e.ref] = self._account[e.ref] = e
        if e.op == "declare":
            self._lines[e.ref.item] = e
        if e.op == "correct":
            t = e.data["target"]
            if t not in self._corrections or self._corrections[t].at < e.at:
                self._corrections[t] = e
                original = self._events[t]
                if e.data["erroneous"] or e.data["relocated"]:
                    self._account.pop(t, None)
                else:
                    self._account[t] = replace(original, at=e.data["effective"],
                                               data=e.data["values"] if original.op == "state" else original.data)
        if e.after is not None or e.op == "correct":
            self._index_order()
        if self._maintain:
            projects = {x.data["project"] for x in self._lines.values()}
            projects.update(x.data["project"] for x in self._events.values() if x.op == "review")
            for project in projects:
                self._materialize(project)

    def _through(self, at, *ops):
        return (e for e in self._account.values() if e.at <= at and (not ops or e.op in ops))

    def _check_after(self, ref, at):
        _require(isinstance(ref, Quad) and ref in self._account and self._account[ref].at <= at,
                 "unordered_origin")

    def _index_order(self):
        """Retain exact witnesses for visibility checks, contract only across issues."""
        links = defaultdict(list)
        graph = TopologicalSorter()
        for e in self._account.values():
            if e.after is None or e.after not in self._account or self._account[e.after].at != e.at:
                continue
            later, earlier = _issue_key(e.ref, e.at), _issue_key(e.after, e.at)
            if later != earlier:
                graph.add(later, earlier)
                links[later].append((earlier, e.ref, e.after))
        # Two individually acyclic row chains can put entire issues in a cycle.
        try:
            graph.prepare()
        except CycleError as exc:
            raise WriteError("inconsistent_order") from exc
        self._issue_links = dict(links)

    def _follows(self, later, earlier, *, at=None, after=None):
        """Equal-tick order, including a pending admission's own @after witness."""
        if at is None:
            event = self._account[later]
            at, after = event.at, event.after
        if earlier not in self._account or self._account[earlier].at != at:
            return False
        start, target = _issue_key(later, at), _issue_key(earlier, at)
        if start == target:
            # Different rows within one issuance have no implied internal order.
            while after in self._account and _issue_key(after, self._account[after].at) == start:
                if after == earlier:
                    return True
                after = self._account[after].after
            return False
        pending = [start]
        if after in self._account and self._account[after].at == at:
            pending.append(_issue_key(after, at))
        seen = set()
        while pending:
            key = pending.pop()
            if key == target:
                return True
            if key not in seen:
                seen.add(key)
                # A participant may lack a connecting issue in the middle.
                pending.extend(prior for prior, q, anchor in self._issue_links.get(key, ())
                               if q in self._account and anchor in self._account)
        return False

    def _precedes(self, earlier, later):
        """Strict effective order, including explicit sequence at equal ticks."""
        a, b = self._account[earlier], self._account[later]
        return a.at < b.at or (a.at == b.at and earlier != later and self._follows(later, earlier))

    def chain_order(self, at, excluded=()):
        """Order evidence for ChainEngine, from the same visible account as read().

        A resolved field can disappear from the tie set while still ordering
        two whole issues. A later withdrawal can also stand in for the exact
        carrier it removed. Neither fact can be reconstructed from values.
        """
        after, ticks, withdrawals = [], {}, {}
        for e in self._through(at):
            if e.ref in excluded:
                continue
            target = e.data.ref if e.op == "withdraw" else None
            for ref in dict.fromkeys((e.after, target)):
                if ref is None or ref in excluded or ref not in self._account:
                    continue
                tick = self._account[ref].at
                if tick > at:
                    continue
                ticks[e.ref], ticks[ref] = e.at, tick
                if ref == e.after:
                    after.append((e.ref, ref))
                if ref == target and tick < e.at:
                    withdrawals[e.ref] = ref
        return dict(after=after, issue_ticks=ticks, withdrawals=withdrawals)

    def _line(self, line, at):
        _require(line in self._lines, "unknown_option")
        event = self._lines[line]
        _require(event.at <= at, "unavailable_at_cutoff")
        return event.data

    def _parents(self, line):
        result = set()
        todo = list(self._lines[line].data["parents"])
        while todo:
            p = todo.pop()
            if p not in result:
                result.add(p)
                todo.extend(self._lines[p].data["parents"])
        return result

    def declare(self, ref, at, project, group=None, parents=(), *, source=None, takes=(), combination=False):
        """Group IDs represent declared sets. A sub option derives its source's parents."""
        parents = tuple(parents)
        takes = tuple(takes)
        _require(len(takes) == len(set(takes)), "duplicate_selector")
        _require(ref.option is None and project and ref.item not in parents
                 and not ref.item.startswith("@work/"), "invalid_declaration")
        if source:
            src = self._line(source, at)
            _require(src["group"] and not group and not combination and not parents, "invalid_source")
            _require(src["project"] == project, "wrong_project")
            parents = src["parents"]
        elif combination:
            _require(not group and len(set(parents)) >= 2, "invalid_combination")
        else:
            _require(group and not takes, "invalid_declaration")
        data = dict(project=project, group=group, parents=frozenset(parents), source=source,
                    takes=frozenset(takes), combination=combination)
        event = Event(ref, at, "declare", data)
        if self._retry(event):
            return ref
        _require(ref.item not in self._lines, "occupied")
        if combination:
            _require(not any(e.op == "register" and e.ref.item == ref.item
                             for e in self._account.values()), "occupied")
        if group:
            _require(all(line.data["project"] == project for line in self._lines.values()
                         if line.data["group"] == group), "wrong_project")
        closure = set(parents)
        for p in parents:
            parent = self._line(p, at)
            _require(parent["group"], "invalid_parent")
            closure.update(self._parents(p))
        self.selection(project, closure, at)
        _require(not group or group not in {self._lines[p].data["group"] for p in closure},
                 "same_set")
        if source:
            self._check_takes(source, data["takes"], at)
        return self._add(event)

    def selection(self, project, members, at):
        if isinstance(members, Quad):
            e = self.exact(members)
            _require(e.op == "register" and e.at <= at, "unavailable_at_cutoff")
            _require(e.data[0] == project, "wrong_project")
            members = e.data[1]
        try:
            chosen = frozenset(members)
        except TypeError as exc:
            raise WriteError("invalid_design") from exc
        _require(all(isinstance(name, str) and name for name in chosen), "invalid_design")
        groups = {}
        for name in sorted(chosen):
            d = self._line(name, at)
            _require(d["project"] == project, "wrong_project")
            _require(not d["combination"], "combination_not_selectable")
            _require(d["parents"] <= chosen, "missing_parent")
            owner = d["source"] or name
            group = self._lines[owner].data["group"]
            _require(groups.setdefault(group, owner) == owner, "same_set")
        return chosen

    def _admit(self, event):
        if self._retry(event):
            return event.ref
        name = event.ref.option
        if name is not None:
            d = self._line(name, event.at)
            _require(not d["source"], "read_only_sub_option")
            _require(self.standing(name, event.at) == "open", "line_closed")
        return self._add(event)

    @staticmethod
    def _values(values):
        _require(values is None or isinstance(values, dict) and values and
                 all(isinstance(k, str) and k and not k.startswith("@") for k in values), "invalid_statement")
        check_numbers(values)
        normalized = normalize(values)
        _typed(normalized)
        return normalized

    def state(self, ref, at, values, *, after=None):
        return self._admit(Event(ref, at, "state", self._values(values), after))

    def _connection_state(self, ref, at, start, end, after=None):
        """Resolve the prior issued pair on this line, including inherited acts."""
        if after is not None:
            self._check_after(after, at)
        lines = set()
        if ref.option is not None:
            self._line(ref.option, at)
            lines = self._parents(ref.option) | {ref.option}
        pair = Field(start, end, edge=True)
        positions = self._compose(at, lines).get(pair, ())
        if not positions:
            return None
        _require(len(positions) == 1, "ambiguous_connection")
        position, = positions
        _require(all(self._account[o.ref].at < at or self._follows(ref, o.ref, at=at, after=after)
                     for o in position.origins), "ambiguous_connection")
        return position.value

    def connection(self, ref, at, start, end, active=True, *, after=None):
        _require(isinstance(start, str) and start and isinstance(end, str) and end
                 and type(active) is bool, "invalid_connection")
        event = Event(ref, at, "connection", (start, end, active), after)
        if not active and not self._retry(event):
            _require(self._connection_state(ref, at, start, end, after) is True, "10.2.8")
        return self._admit(event)

    def withdraw(self, ref, at, target, *, after=None):
        event = self.exact(target.ref)
        _require(event.op == "state" and target.prop in (event.data or {}) and event.at <= at, "invalid_target")
        permitted = {None, ref.option}
        if ref.option:
            self._line(ref.option, at)
            permitted |= self._parents(ref.option)
        _require(target.ref.option in permitted, "unreachable_target")
        return self._admit(Event(ref, at, "withdraw", target, after))

    def _selectors(self, name, at):
        edits = list(self._through(at, "consider"))
        changes = [e for e in edits if e.ref.item == name]
        if changes:
            return max(changes, key=lambda e: e.at).data
        return self._line(name, at)["takes"]

    def _check_takes(self, source, takes, at):
        _require(takes, "empty_selection")
        carriers = self._current_elements(source, at)
        premises = set()
        for sel in takes:
            _require(sel.ref.option == source, "wrong_line")
            ev = self.exact(sel.ref)
            _require(ev.at <= at, "unavailable_at_cutoff")
            if ev.op == "withdraw" and ev.data.ref.option == source:
                premises.add(ev.data)
        _require(premises <= takes, "incomplete_selection")
        _require(takes <= carriers | premises, "stale_selection")

    def consider(self, ref, at, takes):
        takes = tuple(takes)
        _require(len(takes) == len(set(takes)), "duplicate_selector")
        event = Event(ref, at, "consider", frozenset(takes))
        if self._retry(event):
            return ref
        d = self._line(ref.item, at)
        _require(ref.option is None and d["source"], "invalid_source")
        _require(self.standing(ref.item, at) == "open", "line_closed")
        _require(all(e.ref.item != ref.item or e.at != at for e in self._through(at, "consider")),
                 "unordered_control")
        self._check_takes(d["source"], event.data, at)
        return self._add(event)

    def retire(self, ref, at):
        d = self._line(ref.item, at)
        _require(ref.option is None, "invalid_control")
        if ref in self._events:
            old = self._events[ref]
            _require(old.at == at and old.op == "retire", "occupied")
            return ref
        _require(self.standing(ref.item, at) == "open", "line_closed")
        basis = self._selectors(ref.item, at) if d["source"] else frozenset()
        return self._add(Event(ref, at, "retire", basis))

    def _events_for(self, name, at):
        source = self._lines[name].data["source"] if name else None
        takes = self._selectors(name, at) if source else None
        for e in self._through(at, "state", "withdraw", "connection"):
            if e.ref.option != (source or name):
                continue
            whole = Selector(e.ref)
            if e.op == "connection":
                if takes is None or whole in takes:
                    a, b, active = e.data
                    yield Field(a, b, edge=True), Position("edge", active, frozenset([whole]), e.at)
            elif e.op == "withdraw":
                if takes is None or whole in takes:
                    t = e.data
                    yield Field(t.ref.item, t.ref.source, t.prop), Position(
                        "withdrawn", None, frozenset([whole]), e.at)
            elif e.data is None:
                if takes is None or whole in takes:
                    yield Field(e.ref.item, e.ref.source), Position("removed", None, frozenset([whole]), e.at)
            else:
                for k, v in e.data.items():
                    sel = Selector(e.ref, k)
                    if takes is None or sel in takes:
                        yield Field(e.ref.item, e.ref.source, k), Position("stated", v, frozenset([sel]), e.at)

    def _maximal_positions(self, tied):
        """Within one field and tick, a known predecessor cannot be current."""
        return [p for p in tied if not any(self._follows(y.ref, x.ref)
                for q in tied if p is not q for x in p.origins for y in q.origins)]

    def _local(self, name, at):
        rows = defaultdict(list)
        for f, pos in self._events_for(name, at):
            rows[f].append(pos)
        out = {}
        for f, positions in rows.items():
            if f.prop:
                positions += [Position("stated", None, p.origins, p.at)
                              for p in rows.get(Field(f.item, f.source), [])]
            # Withdrawal of a superseded carrier has no effect.
            valid = []
            alternatives = {}
            withdrawn = {}
            for p in positions:
                if p.state == "withdrawn":
                    act = next(iter(p.origins)).ref
                    t = self._events[act].data
                    if t.ref not in self._account or t.prop not in (self._account[t.ref].data or {}):
                        continue
                    if self._precedes(act, t.ref):
                        continue
                    if any(q.state != "withdrawn" and self._precedes(t.ref, o.ref)
                           and self._precedes(o.ref, act) for q in positions for o in q.origins):
                        continue
                    # A sub option reads the selected acts and premises as its
                    # source's own. Only an actual ancestor needs inheritance.
                    if name and t.ref.option != (self._lines[name].data["source"] or name):
                        # Once a local statement governs, even a newer ancestor
                        # carrier is masked and cannot be withdrawn here.
                        if any(q.state != "withdrawn" and self._precedes(o.ref, act)
                               for q in positions for o in q.origins):
                            continue
                        inherited = self._compose(p.at, self._parents(name)).get(f, ())
                        if len(inherited) != 1 or t not in inherited[0].origins:
                            continue
                    # Only issues that could win the original tie survive as
                    # alternatives. A withdrawal never revives their predecessors.
                    withdrawn[t.ref] = p
                    tied = [q for q in positions if q.state != "withdrawn"
                            and q.at == self._account[t.ref].at < p.at]
                    alternatives[act] = [q for q in self._maximal_positions(tied)
                                         if all(o.ref != t.ref for o in q.origins)]
                valid.append(p)
            if valid:
                last = max(p.at for p in valid)
                active = [p for p in valid if p.at == last and (not f.prop or p.state != "removed")]
                if len(active) > 1:
                    active = self._maximal_positions(active)
                if alternatives:
                    # A second withdrawal of a different tied carrier cannot
                    # revive the first. Keep the act for each possible winner.
                    active += [withdrawn.get(next(iter(q.origins)).ref, q)
                               for p in active for o in p.origins
                               for q in alternatives.get(o.ref, ())]
                if active:
                    out[f] = _collapse(active)
        return out

    def _current_elements(self, name, at):
        return frozenset(o for candidates in self._local(name, at).values()
                         for p in candidates for o in p.origins)

    def _live(self, at):
        withdrawn = {e.data for e in self._through(at, "cancel")}
        return [e for e in self._through(at, "direct", "support") if e.ref not in withdrawn]

    def _evidence(self, decision, need, at):
        """The first qualifying issuance is terminal, even if later superseded."""
        answers = [(e.at, "withdrawn", Selector(e.ref)) for e in self._through(at, "cancel")
                   if e.data == decision.ref]
        barrier = Field(need.field.item, need.field.source)
        restores = need.field.prop and any(n.field == barrier for n in decision.data.needs)
        for f, p in self._events_for(None, at):
            origin = next(iter(p.origins))
            if p.at < decision.at or p.at == decision.at and self._precedes(origin.ref, decision.ref):
                continue
            if f == need.field and p.meaning() == need.proposed.meaning():
                if restores:
                    removals = [o.ref for k, r in self._events_for(None, p.at) if k == barrier
                                for o in r.origins if not self._precedes(o.ref, decision.ref)]
                    if not any(self._precedes(r, origin.ref) for r in removals):
                        if any(not self._precedes(origin.ref, r) for r in removals):
                            answers.append((p.at, "ambiguous", origin))
                        continue
                if p.state == "withdrawn":
                    current = self._local(None, p.at).get(f, ())
                    if not any(origin in candidate.origins for candidate in current):
                        continue
                    if len(current) > 1:
                        answers.append((p.at, "ambiguous", origin))
                        continue
                answers.append((p.at, "captured", origin))
            elif (need.field.prop and need.proposed.meaning() == ("stated", canonical(None)) and
                  f == Field(need.field.item, need.field.source) and p.state == "removed"):
                if any(key == need.field and self._precedes(o.ref, origin.ref)
                       for key, prior in self._events_for(None, p.at) for o in prior.origins):
                    answers.append((p.at, "captured", origin))
        for e in self._through(at, "release"):
            if e.data == need.expectation and e.at >= decision.at:
                answers.append((e.at, "released", Selector(e.ref)))
        if not answers:
            return "outstanding", frozenset()
        first = min(a[0] for a in answers)
        states = {a[1] for a in answers if a[0] == first}
        return (states.pop() if len(states) == 1 else "ambiguous",
                frozenset(a[2] for a in answers if a[0] == first))

    def _standing(self, decisions, at):
        states = {self._evidence(e, n, at)[0] for e in decisions for n in e.data.needs}
        if "ambiguous" in states:
            return "ambiguous"
        if "outstanding" in states:
            return "accepted"
        return "released" if "released" in states else "captured"

    def adoption(self, ref, at):
        e = deepcopy(self._account.get(ref))
        _require(e is not None and e.op == "direct" and e.at <= at, "unavailable_at_cutoff")
        source = self._lines[e.data.line].data["source"]
        stale = frozenset(e.data.basis) - self._current_elements(source, at) if source else frozenset()
        return dict(standing=self._standing([e], at) if e in self._live(at) else "withdrawn",
                    duties=[(n, *self._evidence(e, n, at)) for n in e.data.needs],
                    basis=e.data.basis, stale=stale)

    def standing(self, name, at):
        d = self._line(name, at)
        live = self._live(at)
        named = [e for e in live if name in e.data.named]
        if named:
            return self._standing(named, at)
        if any(e.ref.item == name for e in self._through(at, "retire")):
            return "retired"
        if d["source"]:
            source = self.standing(d["source"], at)
            return source if source in ("retired", "not_taken", "resolved", "captured", "released") else "open"
        others = {line for e in live for line in e.data.named}
        if d["group"] and any(self._lines[n].data["group"] == d["group"] for n in others):
            return "not_taken"
        if any(self.standing(p, at) == "not_taken" for p in d["parents"]):
            return "not_taken"
        decided = set()
        for e in self._through(at, "retire"):
            if self._lines[e.ref.item].data["source"] == name:
                decided.update(e.data)
        for e in live:
            if e.op == "direct" and self._lines[e.data.line].data["source"] == name:
                decided.update(e.data.basis)
        elements = self._current_elements(name, at)
        return "resolved" if elements and elements <= decided else "open"


    def _projections(self, project, at):
        rows = defaultdict(list)
        for e in self._live(at):
            if e.data.project != project:
                continue
            for n in e.data.needs:
                state, _ = self._evidence(e, n, at)
                _require(state != "ambiguous", "unordered_control")
                if state == "outstanding":
                    p = n.proposed
                    rows[n.field].append(Position(p.state, p.value,
                        p.origins | {Selector(e.ref)}, e.at))
        # Preserve each directive until _compose has applied its own
        # restoration exception. Only then merge equal surviving candidates.
        return rows

    def _compose(self, at, lines, projections=None, restrict=None):
        """Maximal addressed lines govern independently per field (§13.4).

        Keep whole removals as explicit rows. Materialize empty properties only for
        previously described positions. A later first base issue remains masked.
        """
        data = {None: self._local(None, at)}
        parents = {None: set()}
        if projections is not None:
            data[False] = projections
            parents[False] = {None}
        for name in lines:
            rows = self._local(name, at)
            if restrict and name in restrict:
                rows = restrict[name]
            data[name] = rows
            parents[name] = self._parents(name) | {None}
            if projections is not None:
                parents[name].add(False)
        keys = set().union(*(row.keys() for row in data.values()))
        result = {}
        for key in keys:
            whole = Field(key.item, key.source)
            governing = {n for n, row in data.items() if key in row or (key.prop and whole in row)}
            maximal = governing - set().union(*(parents[n] for n in governing))
            eligible = []
            for n in maximal:
                if key in data[n]:
                    eligible.extend(data[n][key])
                    # Incomparable projected removals and values both apply.
                    if n is not False:
                        continue
                if key.prop and whole in data[n]:
                    for p in data[n][whole]:
                        if n is False and any(
                                candidate.state == "stated" and
                                any(o.ref in {s.ref for s in p.origins}
                                    and self._events[o.ref].op == "direct" for o in candidate.origins)
                                for candidate in data[n].get(key, ())):
                            continue  # this directive restores the property after removal
                        if (n is False and key in data[n]) or any(
                                f == key and old.at <= p.at
                                for a in (parents[n] | {n}) if a is not False
                                for f, old in self._events_for(a, at)):
                            eligible.append(Position("stated", None, p.origins, p.at))
            if eligible:
                result[key] = _collapse(eligible)
        return result

    def read(self, at, mode="base", *, project=None, members=(), option=None, _issued_only=False):
        """Return Field -> tuple[Position, ...]. More than one position is ambiguity."""
        _require(mode in ("preview", "option", "directed", "governing", "base"), "invalid_mode")
        _require(project or mode == "base", "missing_project")
        _require((not members or mode == "preview") and (bool(option) == (mode == "option")),
                 "invalid_design")
        lines = set()
        projections = None
        restrict = {}
        if mode == "preview":
            lines.update(self.selection(project, members, at))
            lines.update(e.ref.item for e in self._through(at, "declare")
                         if e.data["combination"] and e.data["project"] == project
                         and e.data["parents"] <= lines)
        if mode in ("directed", "option") and not _issued_only:
            projections = self._projections(project, at)
        if mode == "option":
            d = self._line(option, at)
            _require(d["project"] == project and not d["combination"], "wrong_project")
            lines.update(p for p in self._parents(option) if self.standing(p, at) == "open")
            status = self.standing(option, at)
            if status in ("open", "accepted"):
                lines.add(option)
            if status == "accepted":
                # Accepted contributions come from the admitted basis. A correction
                # or backfill changes a preview, never the accepted commitment.
                own = defaultdict(list)
                for e in self._live(at):
                    if option not in e.data.named:
                        continue
                    for n in e.data.needs:
                        if self._evidence(e, n, at)[0] != "outstanding":
                            continue
                        if any(o.ref.option == (d["source"] or option)
                               and (n.field.edge or o.ref.source == n.field.source)
                               for o in n.proposed.origins):
                            own[n.field].append(n.proposed)
                if _issued_only:
                    restrict[option] = {f: ps for f, ps in self._local(option, at).items() if f in own}
                else:
                    restrict[option] = {f: _collapse(ps) for f, ps in own.items()}
        return deepcopy(self._compose(at, lines, projections, restrict))

    def difference(self, line, at, by=None):
        """Compute the decision against issued base. 'by' maps a proposed field to its issuer."""
        return self._difference(line, at, by, admission=True)

    def _difference(self, line, at, by, *, admission, binding_origins=None):
        self._line(line, at)
        lines = self._parents(line) | {line}
        # Automatic combination lines are preview-only until explicitly directed.
        base = self._local(None, at)
        selected = self._compose(at, lines)
        # A correction can remove a proposal after a valid admission. Drift
        # must still report the lost position under its frozen owing source.
        if admission:
            for field, issuer in (by or {}).items():
                _require(isinstance(field, Field) and not field.edge and isinstance(issuer, str) and issuer
                         and field in selected and any(o.ref.option for p in selected[field] for o in p.origins),
                         "invalid_binding")
                # A wire binding names an exact proposal. Check it before the
                # issuing source can make the difference disappear.
                if binding_origins is not None:
                    origin = binding_origins[field]
                    _require(origin.ref.option is not None and
                             any(origin in p.origins for p in selected[field]), "invalid_binding")
        changes = {}
        for f, candidates in selected.items():
            if not any(o.ref.option for p in candidates for o in p.origins):
                continue
            _require(len(candidates) == 1, "ambiguous_difference")
            p, = candidates
            if f.prop and all(o.prop is None and self._events[o.ref].op == "state" for o in p.origins):
                continue  # the whole removal supplies the difference once
            dest = f._replace(source=(by or {}).get(f, f.source))
            _require(not f.edge or dest == f, "invalid_connection")
            before = base.get(dest, ())
            _require(len(before) <= 1, "ambiguous_difference")
            if not before and (p.state == "withdrawn" or (f.edge and not p.value)):
                continue
            same = before and before[0].meaning() == p.meaning()
            if p.state == "removed":
                same = same and not any(k.prop and (k.item, k.source) == (dest.item, dest.source)
                                        and any(self._precedes(r.ref, x.ref)
                                                for r in before[0].origins for pos in ps for x in pos.origins)
                                        for k, ps in base.items())
            elif f.prop and Field(f.item, f.source) in selected:
                removal = selected[Field(f.item, f.source)]
                if any(o.ref.option is not None for x in removal for o in x.origins):
                    same = False  # evaluate a restoration against the post-removal design
            if same:
                continue
            _require(dest not in changes, "duplicate_binding")
            changes[dest] = p
        return deepcopy(changes)

    def direct(self, ref, at, line, *, by=None, requires=None, after=None, expectations=None,
               _resolved_units=None):
        """Validate and freeze the complete difference in one insertion.

        Optional 'requires' is the reviewed difference for optimistic validation.
        'expectations' binds every value/removal to a resolved base selector.
        The native wire reader validates the actual expectation payload.
        Replaying a directive never compares it with the current difference.
        """
        def signature(changes):
            return {f: (p.meaning(), p.origins) for f, p in changes.items()}

        by = dict(by or {})
        _require(ref.option is None, "invalid_control")
        _require(expectations is None or isinstance(expectations, dict), "invalid_expectation")
        if ref in self._events:
            old = self._events[ref]
            _require(old.op == "direct" and old.at == at and old.data.line == line and old.data.by == by
                     and old.after == after and expectations == self._bound_units.get(ref),
                     "occupied")
            if requires is not None:
                _require(signature(requires) == signature({n.field: n.proposed for n in old.data.needs}),
                         "occupied")
            return ref
        d = self._line(line, at)
        if after is not None:
            self._check_after(after, at)
        _require(d["project"] == ref.item, "wrong_project")
        named = frozenset(self._parents(line) | {line})
        _require(not any(e.ref.item in named for e in self._through(at, "retire")), "line_closed")
        if d["combination"]:
            _require(all(any(p in e.data.named for e in self._live(at)) for p in d["parents"]),
                     "parents_not_directed")
        try:
            changes = self.difference(line, at, by)
        except WriteError as error:
            if error.code != "ambiguous_difference":
                raise
            raise WriteError("incomplete_directive") from error
        if requires is not None:
            _require(signature(changes) == signature(requires), "incomplete_directive")
        if expectations is not None:
            requested = {f for f, p in changes.items() if p.state in ("stated", "removed")}
            _require(set(expectations) == requested, "incomplete_directive")
            for field, unit in expectations.items():
                _require(isinstance(field, Field) and isinstance(unit, Selector)
                         and isinstance(unit.ref, Quad) and unit.ref.option is None
                         and isinstance(unit.ref.context, str) and unit.ref.context
                         and (unit.ref.item, unit.ref.source, unit.prop)
                         == (field.item, field.source, field.prop), "invalid_expectation")
                _require(unit.ref != ref and unit.ref not in self._events, "occupied")
        needs = []
        for f, p in sorted(changes.items(), key=lambda pair: repr(pair[0])):
            _require(p.at < at or all(self._account[o.ref].at < at
                                      or self._follows(ref, o.ref, at=at, after=after)
                                      for o in p.origins), "unordered_origin")
            # Only a live outstanding duty can be shared. Each directive still
            # checks freshness against its own effective time on every read.
            shared = {n.expectation for e in self._live(at) for n in e.data.needs
                      if n.field == f and n.proposed.meaning() == p.meaning()
                      and p.state in ("stated", "removed") and self._evidence(e, n, at)[0] == "outstanding"}
            if expectations is not None and f in expectations:
                unit = expectations[f]
                # An explicit target can be shared only during the same continuous
                # outstanding period. A later demand must have a new identity.
                if _resolved_units and unit in _resolved_units:
                    unit = _resolved_units[unit]
                    used = True
                else:
                    used = any(unit in units.values() for units in self._bound_units.values())
                _require(not used or unit in shared, "inactive_expectation")
            else:
                _require(len(shared) <= 1, "ambiguous_support")
                unit = next(iter(shared)) if shared else Selector(ref, str(len(needs)))
            needs.append(Need(f, p, unit))
        basis = self._selectors(line, at) if d["source"] else self._current_elements(line, at)
        decision = Decision(line, named, ref.item, tuple(needs), by, tuple(sorted(basis, key=repr)))
        result = self._add(Event(ref, at, "direct", decision, after))
        if expectations is not None:
            self._bound_units[ref] = dict(expectations)
        return result

    def drift(self, ref):
        event = deepcopy(self._account.get(ref))
        _require(event is not None and event.op == "direct", "invalid_target")
        old = {n.field: n.proposed for n in event.data.needs}
        now = self._difference(event.data.line, event.at, event.data.by, admission=False)
        return {f: (old.get(f), now.get(f)) for f in old.keys() | now.keys()
                if f not in old or f not in now or old[f].meaning() != now[f].meaning()
                or old[f].origins != now[f].origins}

    def cancel(self, ref, at, directive):
        event = Event(ref, at, "cancel", directive)
        if self._retry(event):
            return ref
        _require(ref.option is None and any(e.ref == directive for e in self._live(at)), "invalid_target")
        return self._add(event)

    def release(self, ref, at, expectation):
        event = Event(ref, at, "release", expectation)
        if self._retry(event):
            return ref
        _require(ref.option is None and any(n.expectation == expectation and
                 n.proposed.state in ("stated", "removed") and self._evidence(e, n, at)[0] == "outstanding"
                 for e in self._live(at) for n in e.data.needs), "invalid_target")
        return self._add(event)

    def outstanding(self, at, project):
        """Per unit, retain all live local supports and no already-issued duty."""
        result = defaultdict(set)
        for e in self._live(at):
            if e.data.project == project:
                for need in e.data.needs:
                    if self._evidence(e, need, at)[0] in ("outstanding", "ambiguous"):
                        result[need.expectation].add(e.ref)
        return dict(result)

    def requirement_conflicts(self, at, project):
        needs = [(e.ref, n) for e in self._live(at) if e.data.project == project for n in e.data.needs
                 if self._evidence(e, n, at)[0] == "outstanding"]
        conflicts = set()
        for (left, a), (right, b) in combinations(needs, 2):
            f, g = a.field, b.field
            if f.item != g.item or f.edge != g.edge:
                continue
            if f.edge:
                different = f == g and a.proposed.value != b.proposed.value
            elif f.prop == g.prop:
                different = a.proposed.meaning() != b.proposed.meaning()
            elif None in (f.prop, g.prop):
                different = (left != right and f.source == g.source and
                             (b if f.prop is None else a).proposed.value is not None)
            else:
                different = False
            if different:
                conflicts.add(frozenset((a.expectation, b.expectation)))
        return conflicts

    def inventory(self, scope, at, **frame):
        """Return source-listed reachable Items. Traversal uses active scope edges only."""
        rows = self.read(at, **frame)
        seen = {scope}
        todo = [scope]
        while todo:
            node = todo.pop()
            for f, candidates in rows.items():
                if f.edge and f.item == node:
                    _require(len(candidates) == 1, "ambiguous_scope")
                    if candidates[0].value and f.source not in seen:
                        todo.append(f.source)
                        seen.add(f.source)
        listed = set()
        for f, candidates in rows.items():
            if f.prop and f.item in seen:
                _require(len(candidates) == 1, "ambiguous_position")
                p, = candidates
                if p.state == "stated" and any(o.prop is not None for o in p.origins):
                    listed.add(f.item)
        return listed

    @staticmethod
    def compare(rows):
        """Direct source conflicts with exact carrier evidence, including alternative positions."""
        groups = defaultdict(list)
        for field in rows:
            if field.prop:
                groups[field.item, field.prop].append(field)
        result = {}
        for (item, prop), fields in groups.items():
            for a, b in combinations(sorted(fields), 2):
                sides = rows[a], rows[b]
                outcomes = {x.state == y.state == "stated" and x.meaning() != y.meaning()
                            for x in sides[0] for y in sides[1]}
                if True in outcomes:
                    result[item, prop, a.source, b.source] = (
                        "ambiguous" if False in outcomes else "conflict", sides)
        return result

    def _derive_work(self, at, mode, project, option=None):
        """Derive the owner of each direct comparison. Never record a preview as work."""
        _require(mode != "preview", "untracked_selection")
        memo = {}

        def derive(name):
            if name in memo:
                return memo[name]
            frame = "option" if isinstance(name, str) else ("base" if name is None else "directed")
            rows = self.read(at, frame, project=project, option=name if frame == "option" else None)
            lower = []
            if frame == "directed":
                lower = [None]
            if frame == "option":
                d = self._lines[name].data
                lower = [p for p in d["parents"] if self.standing(p, at) == "open"]
                if d["source"]:
                    lower = [False]
                    if self.standing(d["source"], at) in ("open", "accepted"):
                        lower.append(d["source"])
                if not lower:
                    lower = [False]
            inherited = [derive(p) for p in lower]
            findings = self.compare(rows)
            addresses = {}
            for family, (kind, sides) in findings.items():
                def equivalent(other):
                    if other is None or kind != other[0]:
                        return False
                    for local, under in zip(sides, other[1]):
                        if len(local) != len(under):
                            return False
                        for x, y in zip(local, under):
                            if x.meaning() != y.meaning():
                                return False
                            if x.origins != y.origins:
                                if frame != "option" or not x.origins < y.origins:
                                    return False
                                if not all(self._events[o.ref].op == "direct"
                                           for o in y.origins - x.origins):
                                    return False
                    return True
                matches = set()
                for below in inherited:
                    if equivalent(below["findings"].get(family)):
                        matches.update(below["addresses"][family])
                addresses[family] = matches or {(frame, name if frame == "option" else project if frame == "directed" else None)}
            cleared = set().union(*(b["findings"] for b in inherited)) - findings.keys()
            # Visibility of work left against a removed Item is independent of
            # whether two documents made comparable property statements.
            removed = {f for f, ps in rows.items() if not f.edge and f.prop is None and
                       len(ps) == 1 and ps[0].state == "removed" and not any(
                           k.prop and (k.item, k.source) == (f.item, f.source) and
                           any(p.state == "stated" and any(o.prop for o in p.origins) for p in vs)
                           for k, vs in rows.items())}
            affected = {}
            listed = {}
            for f in removed:
                for k, positions in rows.items():
                    if (k.item != f.item or not k.prop or k.source == f.source or
                            not any(p.state == "stated" and any(o.prop for o in p.origins)
                                    and not any(self._events[o.ref].op in ("direct", "support")
                                                for o in p.origins) for p in positions)):
                        continue
                    key = f, k.source
                    prior = set().union(*(b["listed_against_removal"].get(key, set()) for b in inherited))
                    listed[key] = prior or {self._address(project, frame, name)}
                for event in self._live(at):
                    if event.data.project != project:
                        continue
                    for n in event.data.needs:
                        if (n.field.item != f.item or not n.field.prop or n.proposed.value is None or
                                self._evidence(event, n, at)[0] != "outstanding"):
                            continue
                        key = f, n.expectation
                        prior = set().union(*(b["against_removal"].get(key, set()) for b in inherited))
                        affected[key] = prior or {(frame, name if frame == "option" else
                                                  project if frame == "directed" else None)}
            memo[name] = dict(findings=findings, addresses=addresses, clearings=cleared,
                              against_removal=affected, listed_against_removal=listed)
            return memo[name]

        _require(mode in ("base", "governing", "directed", "option") and (mode != "option" or option),
                 "invalid_design")
        result = derive(option if mode == "option" else False if mode == "directed" else None)
        result["answers"] = {e.ref: self.answer(e.ref, at, mode, project, option)
                             for e in self._through(at, "request")}
        result["requests"] = {r: a for r, a in result["answers"].items() if a["state"] != "fulfilled"}
        result["duties"] = self.outstanding(at, project)
        return result


    def compare_designs(self, at, before, after):
        """Compare two direct designs without registering a selection or writing a story."""
        a, b = (self.read(at, **frame) for frame in (before, after))
        changed = {}
        for f in a.keys() | b.keys():
            old, new = a.get(f, ()), b.get(f, ())
            if {p.meaning() for p in old} == {p.meaning() for p in new}:
                continue
            if max(len(old), len(new)) > 1:
                kind = "ambiguous"
            elif not new:
                kind = "not_stated"
            elif new[0].state in ("removed", "withdrawn"):
                kind = new[0].state
            elif not old:
                kind = "introduced"
            elif new[0].value is None:
                kind = "cleared"
            elif old[0].state == "withdrawn":
                kind = "reasserted"
            else:
                kind = "changed"
            changed[f] = (kind, old, new)
        return changed

    def request(self, ref, at, prop, fresh=False):
        """A resolved, standalone base request for a nonempty value from one document."""
        _require(ref.option is None and isinstance(prop, str) and prop and type(fresh) is bool,
                 "invalid_request")
        return self._add(Event(ref, at, "request", (Field(ref.item, ref.source, prop), fresh)))

    def answer(self, ref, at, mode="base", project=None, option=None, members=()):
        """Earliest eligible direct answer. Never treat a projection as evidence."""
        e = self.exact(ref)
        _require(e.op == "request" and at >= e.at, "unavailable_at_cutoff")
        f, fresh = e.data
        start = e.at
        if mode == "option":
            self._line(option, at)
            start = max(start, self._lines[option].at)
        if mode == "preview":
            # Resolve a registration at the requested cutoff. The earlier
            # design can already answer the request before the set was named.
            members = self.selection(project, members, at)
            for name in members:
                start = max(start, self._lines[name].at)
        ticks = sorted({start} | {x.at for x in self._through(at) if x.at >= start})
        for t in ticks:
            rows = self.read(t, mode, project=project, members=members, option=option,
                             _issued_only=True)
            candidates = rows.get(f, ())
            if len(candidates) > 1:
                return dict(state="ambiguous", at=t, candidates=candidates)
            if candidates:
                p, = candidates
                if p.state == "stated" and p.value is not None and (not fresh or p.at >= e.at):
                    return dict(state="fulfilled", at=t, evidence=p.origins)
        return dict(state="outstanding")

    def simulate(self, at, frame, target, proposal):
        """One exact same-property substitution in an ephemeral comparison (§13.7)."""
        _require(frame["mode"] in ("option", "preview") and proposal.ref.option
                 and target.prop and target.prop == proposal.prop
                 and target.ref.item == proposal.ref.item and target.ref.source != proposal.ref.source,
                 "invalid_assumption")
        rows = self.read(at, **frame)
        for sel in (target, proposal):
            key = Field(sel.ref.item, sel.ref.source, sel.prop)
            positions = rows.get(key, ())
            _require(len(positions) == 1 and positions[0].state == "stated"
                     and positions[0].origins == {sel}, "stale_assumption")
        del rows[Field(target.ref.item, target.ref.source, target.prop)]
        return dict(target=target, proposal=proposal, findings=self.compare(rows))


    def correct(self, ref, at, target, *, values=..., effective=None, erroneous=False, relocated=None):
        """Globally reconstruct a statement or a misdated decision. Exact reads stay raw.

        Each correction is a complete replacement relative to the original.
        A relocation cites an already issued successor and leaves old references intact.
        """
        original = self.exact(target)
        _require(ref.option is None and original.op in ("state", "direct") and type(erroneous) is bool,
                 "invalid_correction")
        move = erroneous or relocated is not None
        _require(not (move and (values is not ... or effective is not None))
                 and not (erroneous and relocated is not None), "invalid_correction")
        if original.op == "direct":
            _require(effective is not None and values is ... and not move, "invalid_correction")
        if relocated is not None:
            replacement = self.exact(relocated)
            _require(replacement.op == original.op and target != relocated and replacement.at <= at
                     and _typed(replacement.data) == _typed(original.data), "invalid_relocation")
        corrected = original.at if effective is None else effective
        _require(type(corrected) is int and type(at) is int and at >= max(original.at, corrected),
                 "invalid_correction")
        data = dict(target=target, effective=corrected, erroneous=erroneous, relocated=relocated,
                    values=(original.data if values is ... else self._values(values))
                    if original.op == "state" else None)
        event = Event(ref, at, "correct", data)
        if self._retry(event):
            return ref
        _require(not any(e.at == at and e.data["target"] == target for e in self._through(at, "correct")),
                 "unordered_control")
        if target.option:
            self._line(target.option, corrected)
        if original.after:
            self._check_after(original.after, corrected)
        _require(not any(e.after == target and e.at < corrected for e in self._account.values()),
                 "unordered_origin")
        if original.op == "direct":
            self._line(original.data.line, corrected)
            _require(all(n.proposed.at < corrected or n.proposed.at == corrected
                         and all(self._follows(target, o.ref, at=corrected, after=original.after)
                                 for o in n.proposed.origins)
                         for n in original.data.needs), "unordered_origin")
            _require(not any(e.data == target and e.at < corrected for e in self._through(at, "cancel")),
                     "invalid_correction")
        return self._add(event)

    def register(self, ref, at, project, members):
        """The first declaration of a selection names its canonical unordered membership."""
        _require(ref.option is None and project, "invalid_registration")
        chosen = self.selection(project, members, at)
        event = Event(ref, at, "register", (project, chosen))
        if self._retry(event):
            return ref
        # Check the requested address even if this membership already has a
        # canonical address, or normalizes to base. Arrival order cannot decide.
        _require(ref.item not in self._lines or not self._lines[ref.item].data["combination"],
                 "occupied")
        canonical_ref = None
        for old in self._account.values():
            if old.op == "register":
                _require(old.ref.item != ref.item or old.data == event.data, "occupied")
                if old.data == event.data:
                    canonical_ref = old.ref
        if not chosen:
            return None
        return canonical_ref or self._add(event)

    def combinations_due(self, at, project):
        named = set().union(*(e.data.named for e in self._live(at) if e.data.project == project))
        return frozenset(e.ref.item for e in self._through(at, "declare")
                         if e.data["project"] == project and e.data["combination"]
                         and e.data["parents"] <= named and e.ref.item not in named)

    def support(self, ref, at, project, expectation):
        """Support one existing, outstanding value duty independently of its directive."""
        _require(ref.option is None, "invalid_control")
        if ref in self._events:
            old = self._events[ref]
            _require(old.at == at and old.op == "support" and old.data.project == project
                     and old.data.needs[0].expectation == expectation, "occupied")
            return ref
        for e in self._live(at):
            if e.data.project != project:
                continue
            for n in e.data.needs:
                if n.expectation == expectation and n.proposed.state in ("stated", "removed") and (
                        self._evidence(e, n, at)[0] == "outstanding"):
                    return self._add(Event(ref, at, "support",
                                          Decision("", frozenset(), project, (n,), {}, (expectation,))))
        raise WriteError("invalid_target")

    @staticmethod
    def _audience(parties):
        _require(not isinstance(parties, str), "invalid_audience")
        ids = frozenset(parties)
        _require(all(isinstance(p, str) and p for p in ids), "invalid_audience")
        return ids

    def issue(self, ref, at, audience=()):
        """Original distribution of all statements under one communication/context."""
        _require(ref.option is None and ref.item == ref.source, "invalid_issuance")
        return self._add(Event(ref, at, "issue", self._audience(audience)))

    def distribute(self, ref, at, issuance, audience):
        e = self.exact(issuance)
        _require(ref.option is None and e.op == "issue" and at >= e.at, "invalid_distribution")
        return self._add(Event(ref, at, "distribute", (issuance, self._audience(audience))))

    def governing(self, at, project):
        """Issued base and decisions coexist. The latter never fill a missing issued value."""
        directives = {e.ref: dict(self.adoption(e.ref, at), at=e.at)
                      for e in self._through(at, "direct") if e.data.project == project}
        return dict(positions=self.read(at), directives=directives,
                    requests={e.ref: self.answer(e.ref, at) for e in self._through(at, "request")},
                    duties=self.outstanding(at, project), conflicts=self.requirement_conflicts(at, project),
                    combinations_due=self.combinations_due(at, project))

    def participant(self, at, party, mode="governing", *, project, option=None, members=()):
        """Recompute using distribution known by cutoff, preserving occurrence dates.

        Structural line declarations are resolved inputs. Unattributed communications
        are excluded explicitly. This is an evidence view, not an access-control API.
        """
        issues = {e.ref: e.data for e in self._through(at, "issue")}
        for d in self._through(at, "distribute"):
            issues[d.data[0]] |= d.data[1]
        view = copy(self)
        view._account = {}
        excluded = {}
        for e in self._through(at):
            if e.op not in ("declare", "register", "issue", "distribute", "correct"):
                source = Quad(e.ref.source, e.ref.context, e.ref.source, None)
                if party not in issues.get(source, ()):
                    excluded[e.ref] = "undistributed" if source in issues else "unattributed"
                    continue
            view._account[e.ref] = e
        report = view.governing(at, project)
        frame = dict(mode=mode, project=project, option=option, members=members)
        report.update(positions=view.read(at, **frame), excluded=excluded,
                      requests={e.ref: view.answer(e.ref, at, **frame)
                                for e in view._through(at, "request")})
        return report

    @staticmethod
    def work_address(project, mode, option=None):
        """Injective names in the reserved work namespace, with null for base."""
        _require(mode != "preview", "untracked_selection")
        _require(mode in ("base", "governing", "directed", "option")
                 and bool(option) == (mode == "option"), "invalid_design")
        if mode in ("base", "governing"):
            return None
        return "@work/" + json.dumps((project, mode, option), separators=(",", ":"))

    @staticmethod
    def _address(project, mode, option):
        if mode in ("base", "governing"):
            return "base", None
        return (mode, option if mode == "option" else project)

    def _materialize(self, project):
        if project not in self._snapshots:
            from .design_history import rebuild
            self._snapshots[project], self._periods[project] = rebuild(self, project)

    def history(self, project, *, mode=None, option=None):
        """Return isolated addressed periods with factual beginnings and exact evidence."""
        self._check_history_frame(project, mode, option)
        self._materialize(project)
        return deepcopy(tuple(row for row in self._periods[project] if mode is None
                              or row["address"] == self._address(project, mode, option)))

    def transition_check(self, project, *, mode=None, option=None):
        """Reconstruct the period inventory and compare it with maintained state."""
        from .design_history import audit
        self._check_history_frame(project, mode, option)
        self._materialize(project)
        return audit(self, project, None if mode is None else self._address(project, mode, option))

    def _check_history_frame(self, project, mode, option):
        if mode is None:
            _require(option is None, "invalid_design")
            return
        self.work_address(project, mode, option)
        if option:
            _require(option in self._lines, "unknown_option")
            line = self._lines[option].data
            _require(line["project"] == project and not line["combination"], "wrong_project")

    def work(self, at, mode, project, option=None):
        """Read the last maintained selection at or before a cutoff."""
        self.work_address(project, mode, option)
        if option is not None:
            d = self._line(option, at)
            _require(d["project"] == project and not d["combination"], "wrong_project")
        self._materialize(project)
        times = self._snapshots[project]
        latest = max((t for t in times if t <= at), default=None)
        address = self._address(project, mode, option)
        if latest is None:
            return dict(findings={}, addresses={}, clearings=set(), against_removal={},
                        listed_against_removal={}, answers={}, requests={}, duties={}, reviews={})
        if "limitation" in times[latest]:
            raise WriteError(times[latest]["limitation"])
        return deepcopy(times[latest][address])

    def review(self, ref, at, project, family, *, mode="base", option=None):
        """Save the exact local story and positions seen. Matching text cannot inherit a review."""
        _require(ref.option == self.work_address(project, mode, option), "invalid_address")
        address = self._address(project, mode, option)
        if ref in self._events:
            old = self._events[ref]
            _require(old.op == "review" and old.at == at and old.data["project"] == project
                     and old.data["family"] == family and old.data["address"] == address, "occupied")
            return ref
        result = self.work(at, mode, project, option)
        _require(address in result["addresses"].get(family, ()), "invalid_target")
        start = next(p["begin"]["at"] for p in self._periods[project]
                     if p["address"] == address and p["kind"] == "conflict" and p["unit"] == family
                     and p["begin"]["at"] <= at and (not p["end"] or p["end"]["at"] > at))
        return self._add(Event(ref, at, "review", dict(project=project, family=family, address=address,
                                                      begin=start, basis=result["findings"][family])))

    def outcomes(self, at, *, limit=64, **frame):
        """Enumerate viable whole issuances at a tie, never independent property choices.

        All records from one source/context move together. Preserve explicit order
        edges between issues. A search budget failure discards the partial sample.
        """
        _require(type(limit) is int and limit > 0, "invalid_limit")
        rows = self.read(at, **frame)
        uncertain = {o.ref for candidates in rows.values() if len(candidates) > 1
                     for p in candidates for o in p.origins}
        # A later withdrawal competes at the original carrier's tick. Its
        # applicability depends on which issue won that earlier tie.
        uncertain.update({self._account[q].data.ref for q in uncertain
                          if q in self._account and self._account[q].op == "withdraw"})
        groups = defaultdict(lambda: defaultdict(list))
        for e in self._through(at, "state", "connection", "withdraw"):
            groups[e.at, e.ref.source][e.ref.context].append(e.ref)
        tied = []
        for key, by_context in sorted(groups.items()):
            chosen = [tuple(sorted(refs, key=repr)) for refs in by_context.values()
                      if uncertain.intersection(refs)]
            if len(chosen) > 1:
                tied.append(sorted(chosen, key=repr))
        candidates = []

        def visit(view, index, remaining, order):
            if len(candidates) > limit:
                return
            if not remaining:
                if index == len(tied):
                    positions = view.read(at, **frame)
                    candidates.append(dict(order=tuple(q for issue in order for q in issue),
                                           positions=positions, findings=self.compare(positions)))
                    return
                visit(view, index + 1, tied[index], order)
                return
            for issue in remaining:
                others = [x for x in remaining if x != issue]
                first = issue[0]
                if any(view._follows(first, other[0]) for other in others):
                    continue
                # The chosen issue precedes every remaining issue in this group.
                # Carry that ordering into the next source too: an explicit
                # cross-source edge may rule out one of its permutations.
                branch = copy(view)
                links = branch._issue_links = view._issue_links.copy()
                tick = self._account[first].at
                for other in others:
                    key = _issue_key(other[0], tick)
                    witness = (_issue_key(first, tick), other[0], first)
                    links[key] = [*links.get(key, ()), witness]
                visit(branch, index, others, order + [issue])

        visit(self, 0, [], [])
        if not candidates or len(candidates) > limit:
            return dict(limitation="order_limit" if candidates else "inconsistent_order",
                        records=tuple(sorted(uncertain, key=repr)), frame=deepcopy(frame))
        return dict(candidates=tuple(candidates))

    def masked(self, at, *, mode="option", project, option=None, members=()):
        """List subsequent ancestral statements, first masking records and covered duties."""
        self.read(at, mode, project=project, option=option, members=members)
        if mode == "preview":
            lines = set(self.selection(project, members, at))
            lines.update(e.ref.item for e in self._through(at, "declare")
                         if e.data["combination"] and e.data["project"] == project
                         and e.data["parents"] <= lines)
        elif mode == "option":
            lines = {line for line in self._parents(option) | {option} if self.standing(line, at) == "open"}
        else:
            lines = set()
        records, duties = {}, defaultdict(set)
        for line in sorted(lines):
            masks = defaultdict(list)
            for f, p in self._events_for(line, at):
                masks[f].append(p)

            def applicable(field):
                return masks[field] + (masks[Field(field.item, field.source)] if field.prop else [])

            for parent in (self._parents(line) & lines) | {None}:
                for f, p in self._events_for(parent, at):
                    earlier = [x for x in applicable(f) if x.at < p.at]
                    if earlier:
                        first = min(x.at for x in earlier)
                        refs = frozenset(o for x in earlier if x.at == first for o in x.origins)
                        for o in p.origins:
                            records[line, o] = refs
            if mode == "option":
                for event in self._live(at):
                    if event.data.project != project:
                        continue
                    for n in event.data.needs:
                        if applicable(n.field) and self._evidence(event, n, at)[0] == "outstanding":
                            duties[n.expectation].add(event.ref)
        return dict(records=records, duties=dict(duties))

    def delta(self, at, before, after):
        """Direct comparison, including Item-level source coverage and finding changes."""
        def summary(frame):
            rows = self.read(at, **frame)
            described = {(f.item, f.source) for f, ps in rows.items() if f.prop and any(
                p.state == "stated" and any(o.prop for o in p.origins) for p in ps)}
            removed = {(f.item, f.source) for f in rows if not f.edge and not f.prop} - described
            return described, removed, self.compare(rows)

        a, gone, left = summary(before)
        b, _, right = summary(after)
        items = {pair: "removed" for pair in a - b}
        items.update({pair: "restored" if pair in gone else "added" for pair in b - a})
        changes = {}
        for family in left.keys() | right.keys():
            if family not in left:
                kind = "introduced"
            elif family not in right:
                kind = "cleared"
            else:
                kind = "persisting" if left[family] == right[family] else "changed"
            changes[family] = kind, left.get(family), right.get(family)
        return dict(items=items, fields=self.compare_designs(at, before, after), findings=changes)
