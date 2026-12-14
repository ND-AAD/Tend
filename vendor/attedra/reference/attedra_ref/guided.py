"""Demand-driven chain reads on a single authorized, resolved frame.

The index is built once per frame. Walks are query-local and never become a
history, a delta base or a cache shared between principals. No model is required.
"""

from __future__ import annotations

from collections import defaultdict
from copy import copy, deepcopy
from dataclasses import dataclass
import re

from .chains import (
    ChainEngine,
    Graph,
    _candidates,
    _report_snapshot,
    _validate_rows,
    as_ref,
)
from .design import Selector


@dataclass(frozen=True)
class Branch:
    """One batch of unopened predecessors, grouped by link and input property."""

    link: str
    property: str
    count: int
    example: str


@dataclass(frozen=True)
class Search:
    report: dict | None
    reason: str
    remaining: tuple[Branch, ...] = ()


class Vocabulary:
    """Exact token sequences, including duplicate aliases and overlapping names."""

    def __init__(self, items, properties, labels=None):
        self._names = defaultdict(set)
        self._lengths = set()
        for kind, group in enumerate((items, properties)):
            for name in group:
                for spelling in {name, labels.get(name, name) if labels else name}:
                    key = self._words(spelling)
                    if key:
                        self._names[key].add((kind, name))
                        self._lengths.add(len(key))

    @staticmethod
    def _words(text):
        return tuple(re.findall(r"[^\W_]+", text.casefold()))

    def match(self, question):
        words = self._words(question)
        matches = [set(), set()]
        for length in self._lengths:
            for i in range(len(words) - length + 1):
                for kind, name in self._names.get(words[i : i + length], ()):
                    matches[kind].add(name)
        return tuple(sorted(m) for m in matches)


class _Index(Graph):
    """Share Graph's validated topology and membership logic. Defer all walks."""

    def _derive(self, old, method):
        self.at = defaultdict(list)
        self.by_item = defaultdict(set)
        self.by_prop = defaultdict(set)
        for f in self.grounds:
            self.at[f.item, f.prop].append(f)
        # Silent inputs are still obligations, even when they have no grounds.
        for place in self.at.keys() | self.incoming.keys():
            self.by_item[place[0]].add(place)
            self.by_prop[place[1]].add(place)

    def roots(self, items, prop):
        if items is None:
            return set(self.by_prop.get(prop, ()))
        if prop is not None:
            return {(i, prop) for i in items}
        return {p for i in items for p in self.by_item.get(i, ())}

    def derive(self, places):
        # No edge from outside a closed set can lead back into it. Preserve
        # every parallel edge and Graph's canonical BFS order within the set.
        g = copy(self)
        if places is not None:
            g.incoming = {p: self.incoming[p] for p in places if p in self.incoming}
            g.outgoing = defaultdict(list)
            for hops in g.incoming.values():
                for h in hops:
                    g.outgoing[h.start].append(h)
            for hops in g.outgoing.values():
                hops.sort()
            g.grounds = [f for p in sorted(places) for f in self.at.get(p, ())]
        g.walks = {}
        g.by_place = defaultdict(list)
        Graph._derive(g, None, "queue")
        # Preserve global diagnostics and frame coverage in the public report.
        g.grounds = self.grounds
        return g


class GuidedEngine:
    """Read-only ChainEngine alternative for reports, traces and gaps.

    The caller supplies an entire preauthorized frame and its order metadata.
    Use a new instance on any revision, frame, grant or perspective change.
    stats describes the last operation. The index is local to a single task.
    """

    def __init__(
        self,
        rows,
        scopes=None,
        frame=None,
        *,
        after=(),
        issue_ticks=None,
        withdrawals=None,
        max_candidates=64,
    ):
        if type(max_candidates) is not int or max_candidates < 1:
            raise ValueError("invalid chain configuration")
        _validate_rows(rows)
        self._size = len(rows)
        self._full = None
        self._index = None
        self.stats = {}
        order = dict(
            after=tuple(after),
            issue_ticks=dict(issue_ticks or {}),
            withdrawals=dict(withdrawals or {}),
        )
        # Even equal values can hide ties between issues. Resolve order on
        # the whole snapshot before allowing any restriction by item.
        candidates = _candidates(deepcopy(rows), **order)
        first = next(candidates, None)
        if first is None or next(candidates, None) is not None:
            self._fallback = ChainEngine(
                rows, scopes, frame, **order, max_candidates=max_candidates
            )
        else:
            self._fallback = None
            self._index = _Index(
                first, deepcopy(scopes or {}), deepcopy(frame or {}), "queue"
            )

        self._terms = None

    def _matches(self, question):
        if self._index is None:
            return [], []
        if self._terms is None:
            self._terms = Vocabulary(self._index.by_item, self._index.by_prop)
        return self._terms.match(question)

    def literal(self, question):
        """Literal identifier matches, for comparing routing strategies only."""
        items, props = self._matches(question)
        if self._index is None or len(items) > 1 or len(props) > 1:
            return None
        return (items[0] if items else None, props[0] if props else None)

    def locate(self, question, *, limit=12):
        """Small suggested focus menu for a trusted host. Never infer authority."""
        if type(limit) is not int or limit < 1:
            raise ValueError("invalid limit")
        if self._index is None:
            return []
        items, props = self._matches(question)
        suggestions = []
        for name in items[:limit] + [None]:
            places = (
                sorted(p[1] for p in self._index.by_item[name])
                if name
                else sorted(self._index.by_prop)
            )
            for prop in dict.fromkeys([None, *props, *places]):
                if prop in places or prop is None:
                    suggestions.append((name, prop))
                    if len(suggestions) == limit:
                        return suggestions
        return suggestions

    def _global(self, prop, items, **kw):
        if self._fallback is not None:
            self.stats = dict(self._fallback.stats, path="candidate_fallback", calls=0)
            return self._fallback._report(prop, items, **kw)
        cached = self._full is not None
        if not cached:
            self._full = self._index.derive(None)
        self._record(self._full, "full_cache" if cached else "full", cached=cached)
        return _report_snapshot(
            ([self._full], self._full.frame, None), prop, items, **kw
        )

    def _record(self, graph, path, *, calls=0, visited=0, edges=0, cached=False):
        self.stats = dict(
            path=path,
            rows=self._size,
            calls=calls,
            visited=visited,
            reverse_edges=edges,
            computed_walks=0 if cached or graph is None else len(graph.walks),
            computed_states=0 if cached or graph is None else graph.computed_states,
            closure_edges_examined=0 if cached or graph is None else graph.examined,
        )

    def explore(
        self,
        property=None,
        items=None,
        *,
        depth=None,
        choose=None,
        budget=32,
        trace=False,
        inventory=(),
    ):
        """Visit n upstream layers, then delegate each next batch to choose.

        None depth means deterministic closure. A trusted local callback receives
        a tuple of Branch objects and returns an index or None to stop. There is
        no clear or negative answer while any branch remains unexamined.
        """
        if depth is not None and (type(depth) is not int or depth < 0):
            raise ValueError("invalid depth")
        if type(budget) is not int or budget < 0:
            raise ValueError("invalid budget")
        if items is not None:
            items = (items,) if isinstance(items, str) else tuple(items)
        if trace and (not items or len(items) != 1 or property is None):
            raise ValueError("trace needs one item and property")
        opts = dict(trace=trace, inventory=inventory)
        if self._fallback is not None or (
            depth is None and items is None and property is None
        ):
            return Search(self._global(property, items, **opts), self.stats["path"])

        index = self._index
        if items is None and property is None:
            roots = index.at.keys() | index.incoming.keys()
        else:
            roots = index.roots(items, property)
        seen = set(roots)
        pending = defaultdict(set)
        calls = edges = 0

        def inspect(places):
            nonlocal edges
            for p in places:
                for h in index.incoming.get(p, ()):
                    edges += 1
                    if h.start not in seen:
                        pending[h.link.prop, h.start[1]].add(h.start)

        inspect(roots)
        level = 0
        while pending:
            if depth is None or level < depth:
                opened = set().union(*pending.values())
                pending.clear()
                level += 1
            else:
                keys = sorted(pending)
                menu = tuple(
                    Branch(*k, len(pending[k]), min(pending[k])[0]) for k in keys
                )
                reason = "depth_limit" if choose is None else "budget"
                if choose is not None and calls < budget:
                    calls += 1
                    choice = choose(menu)
                    if type(choice) is int and 0 <= choice < len(keys):
                        opened = pending.pop(keys[choice])
                        for k in list(pending):
                            pending[k] -= opened
                            if not pending[k]:
                                del pending[k]
                        reason = None
                    else:
                        reason = "stopped" if choice is None else "invalid_choice"
                if reason:
                    self._record(
                        None, reason, calls=calls, visited=len(seen), edges=edges
                    )
                    return Search(None, reason, menu)
            seen.update(opened)
            inspect(opened)
        graph = index.derive(seen)
        self._record(graph, "indexed", calls=calls, visited=len(seen), edges=edges)
        report = _report_snapshot(([graph], graph.frame, None), property, items, **opts)
        return Search(report, "indexed")

    def chain_report(self, property=None, items=None):
        return self.explore(property, items).report

    def chain_trace(self, item, property):
        return self.explore(property, [item], trace=True).report

    def chain_gaps(self, property=None, items=None, *, inventory=()):
        return self.explore(property, items, inventory=inventory).report

    def dead_ends(self, rule=None):
        return self._global(
            None,
            None,
            dead=True,
            rule_filter=as_ref(rule) if isinstance(rule, Selector) else rule,
        )

    def reach(self, origin):
        return self._global(
            None,
            None,
            origin=as_ref(origin) if isinstance(origin, Selector) else origin,
        )
