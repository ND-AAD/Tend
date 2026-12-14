"""Attedra 0.3.0 draft. Finite deterministic derivation on resolved design rows.

The caller supplies one consistent snapshot via Design.read. This module never
writes, delegates to a model or chooses a winning source. See conformance/CHAINS.md.
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, localcontext
from itertools import combinations
from typing import NamedTuple

from . import chain_oracle
from .design import Field, Position, Selector, _issue_key, _typed
from .errors import WriteError
from .native_codec import pack, unpack
from .values import check_numbers, number_in_range


def _wire(x):
    if isinstance(x, Decimal):
        # The receipt stores an exact value without insignificant zeros. Use
        # the same representation before the first checkpoint and on replay.
        # Decimal.normalize() would round long values to the caller's precision.
        value = unpack(pack(x))
        return value if isinstance(value, int) else {"@decimal": str(value).upper()}
    if isinstance(x, dict):
        return {k: _wire(v) for k, v in x.items()}
    if isinstance(x, (set, frozenset)):
        return sorted(map(_wire, x), key=_key)
    if isinstance(x, (list, tuple)):
        return [_wire(v) for v in x]
    return x


def _key(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _unique(values):
    return list({_key(v): v for v in values}.values())


def as_ref(s):
    """Expand a Selector without inventing a base coordinate for option evidence."""
    result = {"@ref": "assertion", **s.ref._asdict()}
    if s.prop is not None:
        result["property"] = s.prop
    return result


def _origins(pos):
    return sorted(
        [as_ref(o) for o in pos.origins],
        key=lambda r: (
            "property" not in r,
            r["source"],
            r["item"],
            r["context"],
            r["option"] or "",
            r.get("property", ""),
        ),
    )


def _name(x):
    return isinstance(x, str) and bool(x) and x != "*" and not x.startswith("@")


def _item_ref(x):
    return (
        isinstance(x, dict)
        and x.keys() == {"@ref", "id"}
        and x["@ref"] == "item"
        and isinstance(x["id"], str)
        and bool(x["id"])
    )


def validate_rule(value):
    """Validate the native *value* form. Call before persisting its assertion."""
    body = value.get("@carry") if isinstance(value, dict) else None
    if not (
        isinstance(body, dict)
        and len(value) == 1
        and body.keys() == {"scope", "along", "toward", "pairs"}
        and _item_ref(body["scope"])
        and _name(body["along"])
        and body["toward"] in ("referrer", "referent")
        and isinstance(body["pairs"], list)
        and body["pairs"]
    ):
        raise WriteError("invalid_carry")
    seen = set()
    for pair in body["pairs"]:
        if not (
            isinstance(pair, list)
            and len(pair) == 3
            and _name(pair[0])
            and _name(pair[1])
            and pair[2] in ("equal", "at_least", "at_most")
            and tuple(pair) not in seen
        ):
            raise WriteError("invalid_carry")
        seen.add(tuple(pair))
    return value


def validate_values(values):
    """Validate native statements at the input boundary, before Design.state."""

    def nested(x):
        if isinstance(x, dict):
            return "@carry" in x or any(nested(v) for v in x.values())
        return isinstance(x, list) and any(nested(v) for v in x)

    check_numbers(values)
    if values is not None:
        if not isinstance(values, dict) or "@carry" in values:
            raise WriteError("invalid_carry")
        for v in values.values():
            if nested(v):
                validate_rule(v)
    return values


def _place(place):
    return {"item": place[0], "property": place[1]}


def _ground(f):
    return dict(item=f.item, source=f.source, property=f.prop)


def _compose(role, test):
    if test == "equal":
        return role
    if role == "plain" or role == test:
        return test
    return None


class Hop(NamedTuple):
    start: tuple
    end: tuple
    test: str
    link: Field
    rule: Field
    pair: int
    index: int | None
    scope: str


class Node(NamedTuple):
    field: Field
    place: tuple
    role: str


@dataclass
class Walk:
    distance: dict
    incoming: dict
    examined: int


def _walk(field, outgoing):
    """The queue is keyed only by ground, place and role. Retain every last step."""
    first = Node(field, (field.item, field.prop), "plain")
    distance = {first: 0}
    incoming = defaultdict(list)
    work = deque([first])
    examined = 0
    while work:
        node = work.popleft()
        for h in outgoing.get(node.place, ()):
            examined += 1
            role = _compose(node.role, h.test)
            if role is None:
                continue
            nxt = Node(field, h.end, role)
            incoming[nxt].append((node, h))
            if nxt not in distance:
                distance[nxt] = distance[node] + 1
                work.append(nxt)
    return Walk(distance, incoming, examined)


def _primary(pos):
    return _origins(pos)[0]


class Graph:
    """Compile a single admissible candidate and track dependencies by ground."""

    def __init__(self, rows, scopes, frame, method, old=None):
        self.rows = rows
        self.scopes = {} if scopes is None else scopes
        self.frame = frame
        self.members = {}
        self.membership_inputs = {}
        self.connections = defaultdict(list)
        self.rules = {}
        self.by_property = defaultdict(list)
        self.invalid = []
        self.absent = []
        self.excluded = []
        self.hops = []
        self.grounds = []
        self.outgoing = defaultdict(list)
        self.incoming = defaultdict(list)
        self.removed = []
        for f, p in sorted(rows.items(), key=lambda x: repr(x[0])):
            if f.edge:
                if p.value:
                    self.connections[f.item].append(f)
                continue
            if p.state == "removed":
                self.removed.append((f, p))
            if p.state != "stated":
                self.absent.append(
                    dict(**_ground(f), reason=p.state, origins=_origins(p))
                )
                continue
            self.by_property[f.prop].append(f)
            self.grounds.append(f)
            if isinstance(p.value, dict) and "@carry" in p.value:
                self.rules[f] = p.value["@carry"]
        for f, body in self.rules.items():
            self._map(f, body)
        self.hops.sort()
        for h in self.hops:
            self.outgoing[h.start].append(h)
            self.incoming[h.end].append(h)
        self._invalid_dependencies()
        # An empty whole Item masks carried values at the addressed property too.
        relevant = defaultdict(set)
        for place in self.incoming.keys() | self.outgoing.keys():
            relevant[place[0]].add(place[1])
        for f, p in self.removed:
            for prop in sorted(relevant[f.item]):
                key = Field(f.item, f.source, prop)
                if key not in rows:
                    rows[key] = Position("stated", None, p.origins, p.at)
                    self.grounds.append(key)
        self.walks = {}
        self.by_place = defaultdict(list)
        self.reused = 0
        self.examined = 0
        self.computed_states = 0
        self._derive(old, method)

    def membership(self, scope):
        # Supplied closures are authoritative. Otherwise only active structural
        # Connections count. A scope always includes itself.
        if scope not in self.members:
            parents = {scope: None}
            inputs = defaultdict(list)
            if scope in self.scopes:
                parents.update({i: None for i in self.scopes[scope]})
            else:
                todo = deque([scope])
                while todo:
                    for edge in self.connections.get(todo.popleft(), ()):
                        inputs[edge.source].append(edge)
                        if edge.source not in parents:
                            parents[edge.source] = edge
                            todo.append(edge.source)
            self.members[scope] = parents
            self.membership_inputs[scope] = inputs
        return self.members[scope]

    def _map(self, rule, body):
        scope = body["scope"]["id"]
        members = self.membership(scope)
        for f in self.by_property[body["along"]]:
            val = self.rows[f].value
            if val is None:
                continue
            refs = val if isinstance(val, list) else [val]
            if not all(_item_ref(v) for v in refs):
                # A malformed forward list supplies no usable target. Bound
                # its possible receivers by the rule's own membership, then
                # propagate uncertainty to places reachable from them.
                receivers = sorted(members) if body["toward"] == "referent" else (
                    [f.item] if f.item in members else []
                )
                for _, dst, _ in body["pairs"]:
                    for receiver in receivers:
                        self.invalid.append(
                            dict(
                                item=receiver,
                                property=dst,
                                scope=scope,
                                link=_ground(f),
                                limitation="invalid_link_value",
                                records=_origins(self.rows[f])
                                + _origins(self.rows[rule]),
                            )
                        )
                continue
            for i, v in enumerate(refs):
                a, b = f.item, v["id"]
                if body["toward"] == "referrer":
                    a, b = b, a
                for k, (src, dst, test) in enumerate(body["pairs"]):
                    if b not in members:
                        self.excluded.append(
                            dict(
                                item=b,
                                property=dst,
                                reason="outside_rule_scope",
                                scope=scope,
                                link=_primary(self.rows[f]),
                                rule=_primary(self.rows[rule]),
                            )
                        )
                        continue
                    self.hops.append(
                        Hop(
                            (a, src),
                            (b, dst),
                            test,
                            f,
                            rule,
                            k,
                            i if isinstance(val, list) else None,
                            scope,
                        )
                    )

    def _invalid_dependencies(self):
        # Traverse once per malformed application, even with many possible
        # receivers in a cyclic scope.
        visited = defaultdict(set)
        invalid, self.invalid = self.invalid, []
        for error in invalid:
            seen = visited[_key(error["records"])]
            start = error["item"], error["property"]
            if start in seen:
                continue
            self.invalid.append(error)
            seen.add(start)
            todo = [start]
            while todo:
                for h in self.outgoing.get(todo.pop(), ()):
                    if h.end not in seen:
                        seen.add(h.end)
                        todo.append(h.end)
                        self.invalid.append({**error, **_place(h.end)})

    def _derive(self, old, method):
        dirty = set()
        if old:
            # A changed path must use a first changed hop. Its prefix was
            # reachable in the old graph. Removed anchors never survive.
            for h in set(old.hops) ^ set(self.hops):
                dirty.update(s.field for s in old.by_place.get(h.start, ()))
            dirty.update(self.rules.keys() ^ old.rules.keys())
        direct = {
            f: ((f.item, f.prop) in self.outgoing and f not in self.rules)
            for f in self.grounds
        }
        if method == "sql":
            derived = chain_oracle.derive(
                [(f, (f.item, f.prop)) for f in self.grounds if direct[f]],
                self.hops,
                Node,
                Walk,
            )
        for f in self.grounds:
            if old and f in old.walks and f not in dirty and method == "queue":
                walk = old.walks[f]
                self.reused += 1
            else:
                if method == "sql" and direct[f]:
                    walk = derived[f]
                else:
                    walk = _walk(f, self.outgoing if direct[f] else {})
                self.examined += walk.examined
                self.computed_states += len(walk.distance)
            self.walks[f] = walk
            for s in walk.distance:
                self.by_place[s.place].append(s)
        for nodes in self.by_place.values():
            nodes.sort(
                key=lambda s: (s.field.source, s.field.item, s.field.prop, s.role)
            )

    def display_hop(self, h):
        witness = []
        parents = self.membership(h.scope)
        node = h.end[0]
        while parents[node]:
            edge = parents[node]
            witness.append(
                dict(
                    start=edge.item, end=edge.source, origins=_origins(self.rows[edge])
                )
            )
            node = edge.item
        links, rules = _origins(self.rows[h.link]), _origins(self.rows[h.rule])
        result = dict(
            link=links[0],
            rule=rules[0],
            pair=h.pair,
            link_origins=links,
            rule_origins=rules,
            scope=h.scope,
            receiver=h.end[0],
            membership=witness[::-1],
            membership_basis="supplied" if h.scope in self.scopes else "connections",
        )
        inputs = self.membership_inputs[h.scope]
        if any(len(inputs[e["end"]]) > 1 for e in witness):
            # Share a finite subgraph of alternatives even for cyclic scopes.
            seen = {h.end[0]}
            pending = [h.end[0]]
            alternatives = []
            while pending:
                for edge in inputs.get(pending.pop(), ()):
                    alternatives.append(
                        dict(
                            start=edge.item,
                            end=edge.source,
                            origins=_origins(self.rows[edge]),
                        )
                    )
                    if edge.item != h.scope and edge.item not in seen:
                        seen.add(edge.item)
                        pending.append(edge.item)
            result["membership_graph"] = alternatives
        if h.index is not None:
            result["index"] = h.index
        return result

    def evidence(self, nodes):
        """Build a finite proof graph even when infinitely many walks exist."""
        hop_ids = {}
        states = {}
        edges = []
        sides = []
        basis = []
        for node in nodes:
            walk = self.walks[node.field]
            pos = self.rows[node.field]
            origins = _origins(pos)
            basis.extend(origins)
            s = node
            route = []
            while walk.distance[s]:
                # First incoming on a breadth-first traversal has minimum length.
                s, h = walk.incoming[s][0]
                route.append(h)
            path = [hop_ids.setdefault(h, len(hop_ids)) for h in reversed(route)]
            side = dict(
                source=node.field.source,
                ground=_ground(node.field),
                role=node.role,
                value=_wire(pos.value),
                end=origins[0],
                origins=origins,
                route=path,
                at=pos.at,
            )
            if self.reporting is not None and node.field.item not in self.reporting:
                side["outside_reporting_scope"] = True
            if any(
                o["item"] != node.field.item or o["source"] != node.field.source
                for o in origins
            ):
                side["origin_kind"] = "required"
            sides.append(side)
            work = [node]
            states[node] = len(states)
            while work:
                cur = work.pop()
                for before, h in walk.incoming.get(cur, ()):
                    if before not in states:
                        states[before] = len(states)
                        work.append(before)
                    edges.append(
                        [
                            states[before],
                            hop_ids.setdefault(h, len(hop_ids)),
                            states[cur],
                        ]
                    )
        support = [self.display_hop(h) for h in hop_ids]
        for h in support:
            basis.extend(h["link_origins"] + h["rule_origins"])
            for e in h.get("membership_graph", h["membership"]):
                basis.extend(e["origins"])
        proof = dict(
            states=[
                dict(**_place(s.place), ground=_ground(s.field), role=s.role)
                for s in states
            ],
            edges=edges,
        )
        return dict(sides=sides, support=support, proof=proof, basis=_unique(basis))

    def distance(self, s):
        return self.walks[s.field].distance[s]

    def header(self, s):
        f = s.field
        head = self.rows.get(Field(f.source, f.source, "duration_unit"))
        if (
            head
            and head.state == "stated"
            and any(
                a.ref.context == b.ref.context and b.ref.option is None
                for a in self.rows[f].origins
                if a.ref.source == f.source and a.prop
                for b in head.origins
            )
        ):
            return head

    def _comparison(self, a, b):
        name = self.frame.get("interpretation") or "literal"
        version = self.frame.get("interpretation_version")
        values = [self.rows[s.field].value for s in (a, b)]
        heads = (
            [self.header(s) for s in (a, b)]
            if name == "duration-minutes" and (a.role, b.role) != ("plain", "plain")
            else [None, None]
        )
        roles = (a.role, b.role)
        key = (
            a.place[1],
            roles,
            tuple(_typed(v) for v in values),
            tuple(h.meaning() if h else None for h in heads),
        )
        if key not in self.cache:
            self.cache[key] = _compare(name, version, values, roles, heads, a.place[1])
        return self.cache[key], [r for h in heads if h for r in _origins(h)]

    def _inherited(self, a, b, kind):
        if not self.distance(a) or not self.distance(b):
            return []
        pred = []
        for s in (a, b):
            steps = {}
            for before, h in self.walks[s.field].incoming[s]:
                if before.role != s.role or self.distance(before) >= self.distance(s):
                    return []
                steps[h] = before
            pred.append(steps)
        x, y = pred
        if (
            not x
            or x.keys() != y.keys()
            or any(self._comparison(x[k], y[k])[0]["kind"] != kind for k in x)
        ):
            return []
        return [_place(p) for p in sorted({k.start for k in x})]

    def pair(self, a, b, detail):
        c, headers = self._comparison(a, b)
        kind = c["kind"]
        finding = kind not in ("match", "compatible", "limited")
        prev = self._inherited(a, b, kind) if finding else []
        out = dict(
            **_place(a.place),
            kind=kind,
            comparison=c,
            family=[*a.place, *sorted([a.field.source, b.field.source])],
            distance=self.distance(a) + self.distance(b),
            inherited=bool(prev),
        )
        if prev:
            out["inherited_from"] = prev
        if detail or finding or kind == "limited":
            out.update(self.evidence([a, b]))
            if headers:
                out["headers"] = headers
                out["basis"] = _unique(out["basis"] + headers)
        else:
            out["sides"] = [
                dict(
                    ground=_ground(n.field),
                    source=n.field.source,
                    role=n.role,
                    end=_primary(self.rows[n.field]),
                    value=_wire(self.rows[n.field].value),
                )
                for n in (a, b)
            ]
        return out

    def report(
        self,
        prop,
        items,
        trace=False,
        origin=None,
        dead=False,
        rule_filter=None,
        inventory=(),
        focus=None,
        blocked=None,
        surviving=None,
    ):
        out = _envelope(self.frame)
        self.cache = {}
        scope = self.frame.get("scope")
        allowed = None
        if isinstance(scope, (list, tuple, set)):
            allowed = {i["id"] if isinstance(i, dict) else i for i in scope}
        elif scope is not None:
            allowed = self.membership(scope["id"] if isinstance(scope, dict) else scope)
        self.reporting = allowed
        chosen = (
            None if items is None else set([items] if isinstance(items, str) else items)
        )

        def wanted(place):
            item, name = place
            return (
                (allowed is None or item in allowed)
                and (chosen is None or item in chosen)
                and (prop is None or prop == name)
            )

        if focus is None:
            out["excluded"].extend(self.excluded)
            out["absent"].extend(
                a for a in self.absent if wanted((a["item"], a["property"]))
            )
        out["limitations"].extend(
            x for x in self.invalid if wanted((x["item"], x["property"]))
        )
        examined = set()
        places = (set(self.by_place) | set(self.incoming)) if focus is None else focus
        if trace:
            places.add((next(iter(chosen)), prop))
        if blocked:
            places -= blocked
            for place in sorted(blocked):
                if wanted(place):
                    out["limitations"].append(
                        dict(**_place(place), limitation="evaluation_limit")
                    )
        visited = []
        for place in sorted(places):
            if not wanted(place):
                continue
            if focus is not None:
                visited.append(place)
            examined.add(place[0])
            nodes = self.by_place.get(place, [])
            if trace:
                for h in self.incoming.get(place, ()):
                    for pred in self.by_place.get(h.start, ()):
                        if _compose(pred.role, h.test) is None:
                            out["excluded"].append(
                                dict(
                                    **_place(place),
                                    reason="opposed_bounds",
                                    hop=self.display_hop(h),
                                    ground=_ground(pred.field),
                                    role=pred.role,
                                )
                            )
            if trace or origin is not None:
                for node in nodes:
                    if origin is None or origin in _origins(self.rows[node.field]):
                        proof = self.evidence([node])
                        out["sides"].append(
                            dict(
                                **_place(place),
                                **proof.pop("sides")[0],
                                **proof,
                                distance=self.distance(node),
                            )
                        )
            if origin is not None:
                continue
            if dead:
                for f, rule in self.rules.items():
                    if rule_filter is not None and rule_filter not in _origins(
                        self.rows[f]
                    ):
                        continue
                    for src, dst, _ in rule["pairs"]:
                        if (
                            nodes
                            and place[1] == src
                            and not any(
                                h.rule == f and h.end[1] == dst
                                for h in self.outgoing.get(place, ())
                            )
                        ):
                            out["gaps"].append(
                                dict(
                                    **_place(place),
                                    kind="dead_end",
                                    rule=_primary(self.rows[f]),
                                    link_property=rule["along"],
                                    output=dst,
                                )
                            )
                continue
            for a, b in combinations(nodes, 2):
                if a.field == b.field:
                    continue
                # A passing pair can still use the original route. Collect the
                # union of its hops before merging candidate snapshots so only
                # a hop absent from every admissible view is reported as lost.
                retained = surviving.get((*place, a.field.source, b.field.source)) if surviving else None
                row = self.pair(a, b, trace or retained is not None)
                if retained is not None:
                    retained.extend(row["support"])
                out["comparisons"].append(row)
                if row["kind"] == "limited":
                    out["limitations"].append({**row, **row["comparison"]})
                elif row["kind"] not in ("compatible", "match"):
                    out["findings"].append(row)
            if nodes:
                for h in self.incoming.get(place, ()):
                    if not self.by_place.get(h.start):
                        out["gaps"].append(
                            dict(
                                **_place(place),
                                kind="silent_hop",
                                input=_place(h.start),
                                hop=self.display_hop(h),
                                counterparts=[
                                    _primary(self.rows[n.field]) for n in nodes
                                ],
                            )
                        )
            for n in nodes:
                if n.role != "plain" and not any(
                    s.role == "plain" and s.field != n.field for s in nodes
                ):
                    out["gaps"].append(
                        dict(**_place(place), kind="open_bound", **self.evidence([n]))
                    )
        for item, name in inventory:
            if (
                wanted((item, name))
                and (item, name) not in (blocked or ())
                and not any(
                    f.item == item and self.rows[f].value
                    for f in self.by_property.get(name, ())
                )
            ):
                out["gaps"].append(dict(item=item, property=name, kind="missing_link"))
        if origin is not None and not out["sides"]:
            if any(origin in _origins(self.rows[f]) for f in self.grounds):
                out["excluded"].append(
                    dict(reason="outside_reporting_scope", origin=origin)
                )
            else:
                out["absent"].append(dict(reason="inactive_origin", origin=origin))
        out["coverage"] = dict(
            items_examined=len(examined),
            rules=[_primary(self.rows[f]) for f in self.rules] if focus is None else [],
            grounds=len(self.grounds),
            evaluations=len(self.cache),
            comparisons=len(out["comparisons"]),
        )
        if focus is not None:
            out["coverage"]["places"] = visited
        return out


def _compare(name, version, values, roles, heads, prop):
    info = {
        "interpretation": name,
        "interpretation_version": version,
        "roles": list(roles),
    }

    def fail(reason="not_comparable"):
        result = dict(info, kind="limited", limitation=reason)
        if reason == "not_comparable":
            result["code"] = "normalization_review_suggested"
        return result

    custom = name in ("duration-minutes", "ordinal")
    if name != "literal" and version != "1":
        return fail("interpretation_unavailable")
    if roles == ("plain", "plain"):
        if name == "literal" or custom:
            same = _typed(values[0]) == _typed(values[1])
        else:
            from .interpretations import get_interpretation

            interp = get_interpretation(name)
            if interp is None:
                return fail("interpretation_unavailable")
            same = interp.equal(*values, prop)
        return dict(info, kind="match" if same else "conflict")
    if roles[0] == roles[1]:
        return dict(info, kind="compatible")
    if not custom:
        return fail(
            "not_comparable" if name == "literal" else "interpretation_unavailable"
        )
    quantities = []
    with localcontext() as ctx:
        ctx.prec = 2100
        for val, h in zip(values, heads):
            factor = 1
            if name == "duration-minutes":
                unit = h.value if h else None
                if isinstance(val, dict) and val.keys() == {"amount", "unit"}:
                    if h and val["unit"] != unit:
                        return fail()
                    val, unit = val["amount"], val["unit"]
                if unit not in ("min", "h"):
                    return fail()
                factor = 60 if unit == "h" else 1
            if type(val) not in (Decimal, int) or not number_in_range(val):
                return fail()
            quantities.append(Decimal(val) * factor)
        if "plain" in roles:
            i = roles.index("plain")
            delta = quantities[i] - quantities[1 - i]
            kind = (
                ("below" if delta < 0 else "match")
                if roles[1 - i] == "at_least"
                else ("above" if delta > 0 else "match")
            )
        else:
            delta = (
                quantities[roles.index("at_most")] - quantities[roles.index("at_least")]
            )
            kind = "excluded" if delta < 0 else "match"
    if not all(number_in_range(x) for x in [*quantities, delta]):
        return fail()
    return dict(
        info,
        kind=kind,
        quantity=_wire(quantities),
        difference=_wire(delta),
        unit="min" if name == "duration-minutes" else "ordinal",
    )


def _envelope(frame):
    return dict(
        frame=_wire(frame),
        findings=[],
        comparisons=[],
        sides=[],
        gaps=[],
        absent=[],
        excluded=[],
        limitations=[],
        ambiguous=[],
        coverage={},
        groups=[],
    )


def _finish(out):
    groups = {}
    for row in out["findings"]:
        k = _key(
            [
                row["property"],
                row["kind"],
                row["comparison"],
                [[s["ground"], s["role"], s["value"]] for s in row["sides"]],
                row.get("headers"),
            ]
        )
        groups.setdefault(
            k, dict(kind=row["kind"], property=row["property"], items=set())
        )["items"].add(row["item"])
    for item in groups.values():
        item["items"] = sorted(item["items"])
        item["distinct_items"] = len(item["items"])
    out["groups"] = list(groups.values())
    out["complete"] = not out["limitations"]
    out["status"] = (
        "conflict"
        if out["findings"]
        else "limited"
        if out["limitations"]
        else "ambiguous"
        if out["ambiguous"]
        else "gap"
        if out["gaps"]
        else "clear"
    )
    out["coverage"].update(
        affected_items=len({f["item"] for f in out["findings"]}),
        gaps=len(out["gaps"]),
        unresolved=len(out["ambiguous"]) + len(out["limitations"]),
        evaluation="complete" if out["complete"] else "incomplete",
        delivery="complete",
    )
    return deepcopy(out)


def _validate_rows(rows):
    for f, choices in rows.items():
        if not choices:
            raise WriteError("missing_position")
        for p in choices:
            if not p.origins:
                raise WriteError("missing_origin")
            if p.state == "stated":
                validate_values({f.prop: p.value})
                if (
                    isinstance(p.value, dict)
                    and "@carry" in p.value
                    and f.item == f.source
                ):
                    raise WriteError("invalid_carry")


class ChainEngine:
    """Evaluate resolved rows. Reuse the same engine only within one visibility boundary."""

    def __init__(
        self,
        rows,
        scopes=None,
        frame=None,
        *,
        method="queue",
        max_candidates=64,
        after=(),
        issue_ticks=None,
        withdrawals=None,
    ):
        if (
            method not in ("queue", "sql")
            or type(max_candidates) is not int
            or max_candidates < 1
        ):
            raise ValueError("invalid chain configuration")
        self.method = method
        self.max_candidates = max_candidates
        self.after = tuple(after)
        self.issue_ticks = dict(issue_ticks or {})
        self.withdrawals = dict(withdrawals or {})
        self.graphs = []
        self.scopes = {}
        self.frame = {}
        self.limited = None
        self._previous = None
        self.update(rows, scopes, frame)

    def update(self, rows, scopes=None, frame=None):
        scopes = deepcopy(self.scopes if scopes is None else scopes)
        frame = deepcopy(self.frame if frame is None else frame)
        _validate_rows(rows)
        graphs = []
        limited = None
        frozen = deepcopy(rows)
        candidates = []
        for candidate in _candidates(frozen, self.after, self.issue_ticks, self.withdrawals):
            if len(candidates) >= self.max_candidates:
                limited = "evaluation_limit"
                break
            candidates.append(candidate)
        if limited:
            # Preserve the settled component when only ordinary, non-structural
            # grounds vary. Never publish the first few explored alternatives.
            stable = {f: ps[0] for f, ps in frozen.items() if len(ps) == 1}
            g = Graph(stable, scopes, frame, self.method)
            links = {r["along"] for r in g.rules.values()}
            tied = [f for f, ps in frozen.items() if len(ps) > 1]
            if all(
                f.prop
                and f.prop not in links | {"duration_unit"}
                and not any(
                    isinstance(p.value, dict) and "@carry" in p.value for p in frozen[f]
                )
                for f in tied
            ):
                g.blocked = {(f.item, f.prop) for f in tied}
                todo = list(g.blocked)
                while todo:
                    for h in g.outgoing.get(todo.pop(), ()):
                        if h.end not in g.blocked:
                            g.blocked.add(h.end)
                            todo.append(h.end)
                graphs.append(g)
            candidates = []
        for candidate in candidates:
            old = self.graphs[0] if len(self.graphs) == 1 and not graphs else None
            graphs.append(Graph(candidate, scopes, frame, self.method, old))
        limited = limited or ("inconsistent_order" if not graphs else None)
        if self.graphs or self.limited:
            prior = (self.graphs, self.frame, self.limited)
            self._impact = _affected(prior, (graphs, frame, limited))
            self._previous = prior
        self.graphs = graphs
        self.frame = frame
        self.scopes = scopes
        self.limited = limited
        self.stats = dict(
            candidates=len(graphs),
            reused_walks=sum(g.reused for g in graphs),
            rows=len(rows),
            computed_states=sum(g.computed_states for g in graphs),
            closure_edges_examined=sum(g.examined for g in graphs),
            computed_walks=sum(len(g.walks) - g.reused for g in graphs),
            hops=sum(len(g.hops) for g in graphs),
            states=sum(sum(map(len, g.by_place.values())) for g in graphs),
        )
        return self.stats.copy()

    def _report(self, prop=None, items=None, **kw):
        return _report_snapshot(
            (self.graphs, self.frame, self.limited), prop, items, **kw
        )

    def delta(self, property=None, items=None):
        """Compare the last two snapshots at affected places, with safe fallback.

        'changed_items' is conservative. A persisting finding is included only
        at a revisited place. No global totals are inferred from a focused delta.
        """
        if self._previous is None:
            raise WriteError("no_previous_snapshot")
        current = (self.graphs, self.frame, self.limited)
        reason, focus = self._impact
        old, new = (
            _report_snapshot(s, property, items, focus=focus)
            for s in (self._previous, current)
        )
        result = compare_chains(old, new)
        if focus is not None:
            places = set(old["coverage"]["places"]) | set(new["coverage"]["places"])
            changed = sorted({p[0] for p in places})
            n = len(places)
        else:
            # No trustworthy smaller impact boundary is available.
            changed = n = None
        result.update(
            mode="full" if reason else "focused",
            fallback_reason=reason,
            changed_items=changed,
            examined_places=n,
            comparisons=len(old["comparisons"]) + len(new["comparisons"]),
            evaluations=sum(r["coverage"].get("evaluations", 0) for r in (old, new)),
        )
        return result

    def chain_report(self, property=None, items=None):
        return self._report(property, items)

    def chain_trace(self, item, property):
        return self._report(property, [item], trace=True)

    def chain_gaps(self, property=None, items=None, *, inventory=()):
        return self._report(property, items, inventory=inventory)

    def dead_ends(self, rule=None):
        return self._report(
            dead=True, rule_filter=as_ref(rule) if isinstance(rule, Selector) else rule
        )

    def reach(self, origin):
        return self._report(
            origin=as_ref(origin) if isinstance(origin, Selector) else origin
        )


def _report_snapshot(snapshot, prop, items, **kw):
    graphs, frame, limited = snapshot
    if limited and graphs and hasattr(graphs[0], "blocked"):
        result = graphs[0].report(prop, items, blocked=graphs[0].blocked, **kw)
    elif limited:
        result = _envelope(frame)
        result["limitations"].append(dict(limitation=limited, scope=frame.get("scope")))
    else:
        result = _merge([g.report(prop, items, **kw) for g in graphs])
    result["coverage"]["candidates"] = len(graphs)
    return _finish(result)


def _affected(before, after):
    """Every changed path has a changed ground or a first changed step."""
    if before[2] or after[2] or len(before[0]) != 1 or len(after[0]) != 1:
        return "unsettled_selection", None
    old, new = before[0][0], after[0][0]
    if old.frame != new.frame:
        return "frame", None
    if old.scopes != new.scopes:
        return "scope", None
    if old.invalid or new.invalid:
        return "invalid_link", None
    if old.frame.get("interpretation") not in (None, "literal") or any(
        h.test != "equal" for g in (old, new) for h in g.hops
    ):
        return "interpretation", None
    changed = set()
    for f in old.rows.keys() | new.rows.keys():
        a, b = old.rows.get(f), new.rows.get(f)
        if (
            a is not None
            and b is not None
            and a.at == b.at
            and a.origins == b.origins
            and a.meaning() == b.meaning()
        ):
            continue
        if f.edge:
            return "scope", None
        if f.prop == "duration_unit":
            return "heading", None
        changed.add(f)
    places = {(f.item, f.prop) for f in changed if f.prop is not None}
    for g in (old, new):
        for h in g.hops:
            if h.link in changed or h.rule in changed:
                places.add(h.end)
    todo = list(places)
    while todo:
        p = todo.pop()
        for g in (old, new):
            for h in g.outgoing.get(p, ()):
                if h.end not in places:
                    places.add(h.end)
                    todo.append(h.end)
    return None, places


def _acyclic(edges):
    indegree = defaultdict(int)
    children = defaultdict(list)
    for a, b in edges:
        indegree[a] += 0
        indegree[b] += 1
        children[a].append(b)
    todo = [a for a in indegree if indegree[a] == 0]
    while todo:
        a = todo.pop()
        del indegree[a]
        for b in children[a]:
            indegree[b] -= 1
            if not indegree[b]:
                todo.append(b)
    return not indegree


def _same_line_tie(p, withdrawals):
    if len(p.origins) <= 1:
        return False
    carriers = [withdrawals.get(o.ref, o.ref) for o in p.origins]
    return len({(q.item, q.source, q.option) for q in carriers}) == 1


def _witnesses(choices, withdrawals, issue_ticks):
    """Undo value coalescing only for competing carriers on the same line.

    A single latest issue can establish a value shared by several issues.
    Keep joint evidence from projections and parallel options together.
    """
    for p in choices:
        if _same_line_tie(p, withdrawals):
            for origin in sorted(p.origins, key=repr):
                tick = issue_ticks.get(origin.ref, p.at)
                yield Position(p.state, p.value, frozenset([origin]), tick)
        else:
            yield p


def _visible_origins(shared, issues, order):
    """Retain only carriers that could be last under this candidate's order.

    Equal values need not multiply the candidate count. A decision on another
    field can still rule out some of the carriers supporting this value.
    """
    if not shared or not order:
        return {}
    predecessors = defaultdict(set)
    for earlier, later in order:
        predecessors[later].add(earlier)
    revised = {}
    for f, p in shared.items():
        pending = [issues[o.ref] for o in p.origins]
        superseded = set()
        while pending:
            for earlier in predecessors.get(pending.pop(), ()):
                if earlier not in superseded:
                    superseded.add(earlier)
                    pending.append(earlier)
        origins = frozenset(o for o in p.origins if issues[o.ref] not in superseded)
        if origins != p.origins:
            revised[f] = Position(p.state, p.value, origins, p.at)
    return revised


def _candidates(rows, after, issue_ticks, withdrawals):
    """Use a consistent winning issue across all tied positions."""
    initial = {key: ps[0] for key, ps in rows.items() if len(ps) == 1}
    shared = {key: p for key, p in initial.items() if _same_line_tie(p, withdrawals)}
    tied = [
        (k, tuple(_witnesses(ps, withdrawals, issue_ticks)))
        for k, ps in sorted(rows.items(), key=lambda pair: repr(pair[0]))
        if len(ps) > 1
    ]
    # Keep sequence witnesses even where ordering has already settled the
    # property on which an @after was recorded. Other subjects of the same
    # two issues can still have an apparent tie.
    ticks = {o.ref: p.at for _, ps in tied for p in ps for o in p.origins}
    ticks.update((o.ref, p.at) for p in shared.values() for o in p.origins)
    ticks.update(issue_ticks)
    issues = {ref: _issue_key(ref, tick) for ref, tick in ticks.items()}
    if not _acyclic(after):
        return
    # An explicit order between two distinct rows of one issue is internal
    # to that issue. Contracting those rows must not create a self-loop.
    edges = {
        (issues.get(earlier, earlier), issues.get(later, later))
        for later, earlier in after
        if issues.get(earlier, earlier) != issues.get(later, later)
    }
    if not _acyclic(edges):
        return
    # A withdrawal after a tie is effective only in histories where its
    # target was current. Use the target's issue for the winner constraints
    # while preserving the withdrawal act itself in the selected evidence.
    for act, target in withdrawals.items():
        if target in issues:
            issues[act] = issues[target]
    pending = [(0, edges, {})]
    while pending:
        i, order, chosen = pending.pop()
        if i == len(tied):
            yield initial | chosen | _visible_origins(shared, issues, order)
            continue
        f, ps = tied[i]
        for winner in reversed(ps):
            add = {
                (issues[loser.ref], issues[first.ref])
                for other in ps
                if other is not winner
                for loser in other.origins
                for first in winner.origins
                if issues[loser.ref] != issues[first.ref]
            }
            if _acyclic(order | add):
                pending.append((i + 1, order | add, chosen | {f: winner}))


def _identity(row):
    return _key(
        [
            row.get("item"),
            row.get("property"),
            row.get("family"),
            row.get("kind"),
            [[s["ground"], s["role"]] for s in row.get("sides", [])],
        ]
    )


def _merge(reports):
    if len(reports) == 1:
        return reports[0]
    result = _envelope(reports[0]["frame"])
    result["coverage"] = reports[0]["coverage"].copy()
    result["coverage"]["by_candidate"] = [r["coverage"] for r in reports]
    for collection in (
        "findings",
        "comparisons",
        "gaps",
        "sides",
        "excluded",
        "absent",
        "limitations",
    ):
        maps = [
            {
                (
                    _identity(x)
                    if collection in ("findings", "comparisons")
                    else _key(x)
                ): x
                for x in report[collection]
            }
            for report in reports
        ]
        for k in sorted(set().union(*(m.keys() for m in maps))):
            variants = _unique(m.get(k) for m in maps)
            if len(variants) == 1:
                result[collection].append(variants[0])
            elif collection == "limitations":
                result[collection].extend(x for x in variants if x)
            elif None not in variants:
                result[collection].append({**variants[0], "alternatives": variants})
            elif collection in ("findings", "gaps", "sides"):
                sample = next(x for x in variants if x)
                result["ambiguous"].append(
                    dict(
                        item=sample.get("item"),
                        property=sample.get("property"),
                        family=sample.get("family"),
                        collection=collection,
                        candidates=variants,
                    )
                )
    return result


def _endpoints(row):
    return _key([row["item"], row["property"], [s["ground"] for s in row["sides"]]])


def _test_pair(row):
    return _endpoints(row), tuple(s["role"] for s in row["sides"])


def _source_roles(row):
    """Allow replacement grounds while preserving which source supplied each bound."""
    return (
        row["item"],
        row["property"],
        tuple(sorted((s["source"], s["role"]) for s in row["sides"])),
    )


def _material(row):
    return _key(
        [
            row["kind"],
            row["comparison"],
            [s["value"] for s in row["sides"]],
            row.get("alternatives"),
        ]
    )


def compare_chains(before, after):
    """Compare the set of findings at each unordered pair of ground positions.

    Match a surviving pair of roles first. If the remaining roles change, keep
    the prior comparison beside its replacement rather than asserting clearance.
    """
    groups = defaultdict(lambda: [{}, {}])
    unknown = []
    for i, report in enumerate((before, after)):
        for row in report["findings"]:
            groups[_endpoints(row)][i][_identity(row)] = row
        blocked = set()
        for x in report["limitations"] + report["ambiguous"]:
            blocked.add((x.get("item"), x.get("property")))
        unknown.append(blocked)
    aligned = {_test_pair(r) for r in after["comparisons"] if r["kind"] == "match"}
    out = dict(
        before=before["frame"],
        after=after["frame"],
        introduced=[],
        cleared=[],
        persisting=[],
        changed=[],
        ambiguous=before["ambiguous"] + after["ambiguous"],
        limitations=before["limitations"] + after["limitations"],
        gaps=after["gaps"],
        complete=before["complete"] and after["complete"],
    )

    def blocked(row, side):
        return any(
            (item, p) in unknown[side]
            for item in (None, row["item"])
            for p in (None, row["property"])
        )

    for key in sorted(groups):
        left, right = groups[key]
        for same in sorted(left.keys() & right.keys()):
            a, b = left.pop(same), right.pop(same)
            bucket = "persisting" if _material(a) == _material(b) else "changed"
            out[bucket].append(
                dict(
                    before=a,
                    after=b,
                    support_changed=a["support"] != b["support"],
                    origins_changed=a["basis"] != b["basis"],
                )
            )
        if left and right:
            earlier = [left[k] for k in sorted(left)]
            later = [right[k] for k in sorted(right)]
            out["changed"].append(
                dict(
                    before=earlier[0],
                    after=later[0],
                    previous_set=earlier,
                    current_set=later,
                    reason="role_or_test_changed",
                )
            )
            continue
        for a in left.values():
            if blocked(a, 1):
                out["ambiguous"].append(
                    dict(before=a, after=None, reason="unsettled_comparison")
                )
            else:
                out["cleared"].append(
                    dict(
                        before=a,
                        reason="alignment"
                        if _test_pair(a) in aligned
                        else "lost_applicability",
                    )
                )
        for b in right.values():
            if blocked(b, 0):
                out["ambiguous"].append(
                    dict(before=None, after=b, reason="unsettled_comparison")
                )
            else:
                out["introduced"].append(b)
    return deepcopy(out)
