"""Disposable PostgreSQL reverse indexes over historical (including displaced) evidence.

An edge is a possible dependency. Resolving the exact source, role, date and
visibility remains the evaluator's job. Nothing here participates in identity.
"""

from collections import Counter, defaultdict, deque

from .adapter import quad
from .design import Quad, Selector
from .native_codec import digest
from .values import iter_refs, parse_json_text


def _exact(ref):
    return "quad:" + digest(ref)


def mentions(event, body):
    """Namespaced keys avoid collisions between IDs, properties and selectors."""
    ref = event.ref
    keys = {"item:" + ref.item, "op:" + event.op, "issuer:" + ref.source}

    def reference(q):
        if q is not None:
            keys.update((_exact(q), "item:" + q.item))
            if q.option:
                keys.add("line:" + q.option)

    if ref.option:
        keys.add("line:" + ref.option)
    reference(event.after)
    for r in iter_refs(body):
        if r["@ref"] == "item":
            keys.update(("item:" + r["id"], "link:" + r["id"]))
        elif r["@ref"] == "assertion":
            reference(quad(r))
        elif r["@ref"] == "connection":
            keys.update(("item:" + r["from"], "item:" + r["to"]))
    op, data = event.op, event.data
    if op == "declare":
        keys.update(
            (
                "project:" + data["project"],
                "item:" + data["project"],
                "line:" + ref.item,
            )
        )
        keys.update("line:" + p for p in data["parents"])
        if data["source"]:
            keys.add("line:" + data["source"])
    if op == "connection":
        keys.update(
            (
                "item:" + data[0],
                "item:" + data[1],
                "project:" + data[0],
                "member:" + data[1],
            )
        )
    if op == "correct":
        reference(data["target"])
        reference(data["relocated"])
        body = data["values"]
        keys.add("item:" + data["target"].item)
        for r in iter_refs(body):
            if r["@ref"] == "item":
                keys.update(("item:" + r["id"], "link:" + r["id"]))
            elif r["@ref"] == "assertion":
                reference(quad(r))
    if op in ("direct", "support"):
        keys.add("item:" + data.project)
        keys.update("line:" + m for m in data.named)
        for n in data.needs:
            keys.update(("item:" + n.field.item, "duty:" + n.field.item))
            if n.field.prop:
                keys.add("property:" + n.field.prop)
            if n.field.edge:
                keys.add("item:" + n.field.source)
            reference(n.expectation.ref)
            for o in n.proposed.origins:
                reference(o.ref)
    if op == "register":
        keys.update("line:" + m for m in data[1])
    if op in ("retire", "consider"):
        keys.add("line:" + ref.item)
    if op == "request" and data[0].prop:
        keys.add("property:" + data[0].prop)
    if op == "review":
        keys.update(
            (
                "item:" + data["family"][0],
                "item:" + data["project"],
                "project:" + data["project"],
                "property:" + data["family"][1],
            )
        )
        for side in data["basis"][1]:
            for pos in side:
                for origin in pos.origins:
                    reference(origin.ref)
        if data["address"][0] == "option":
            keys.add("line:" + data["address"][1])
    if isinstance(data, Selector):
        reference(data.ref)
    if isinstance(data, Quad):
        reference(data)
    if op == "distribute":
        reference(data[0])
    if op in ("state", "correct"):
        for prop, value in (body or {}).items():
            keys.add("property:" + prop)
            if isinstance(value, dict) and "@carry" in value:
                rule = value["@carry"]
                scope = rule["scope"]["id"]
                keys.update(
                    (
                        "rule",
                        "project:" + scope,
                        "item:" + scope,
                        "along:" + rule["along"],
                    )
                )
                for left, right, _ in rule["pairs"]:
                    keys.update(("input:" + left, "output:" + right))
    return sorted(keys)


def describe(account):
    """Classify only isolated base assertions. Omit no controls or tied subjects."""
    indexed = {}
    counts = Counter()
    graph = defaultdict(set)
    along = set()
    for ref, e in account.design._events.items():
        keys = mentions(e, account.rows[ref][1])
        indexed[ref] = keys
        items = {k[5:] for k in keys if k.startswith("item:")}
        counts.update(items)
        along.update(k[6:] for k in keys if k.startswith("along:"))
        for name in items:
            if name != ref.item:
                graph[ref.item].add(name)
                graph[name].add(ref.item)
    # Keep both the original and each intervening correction discoverable
    # through the earliest date they could affect, including a moved link.
    corrected = defaultdict(list)
    for ref, e in account.design._events.items():
        if e.op == "correct":
            corrected[e.data["target"]].append(e)
    for target, events in corrected.items():
        first = min(
            account.design._events[target].at, *(e.data["effective"] for e in events)
        )
        for r in [target, *(e.ref for e in events)]:
            if first < account.design._events[r].at:
                indexed[r] = sorted([*indexed[r], "retimed", "since:" + str(first)])
    for ref, (_, body, receipt, seq) in account.rows.items():
        if seq is not None and ref not in indexed:
            # Wire-only set declarations and expectation records.
            keys = {"item:" + ref.item, "op:" + receipt["op"]}
            if receipt["op"] == "declare_set":
                keys.add("project:" + body["@project"]["id"])
            else:
                keys.update("property:" + prop for prop in (body or {}))
            for r in iter_refs(body):
                if r["@ref"] == "item":
                    keys.add("item:" + r["id"])
                elif r["@ref"] == "assertion":
                    keys.update((_exact(quad(r)), "item:" + r["item"]))
            indexed[ref] = sorted(keys)
            counts.update(k[5:] for k in keys if k.startswith("item:"))
    isolated = set()
    for ref, e in account.design._events.items():
        if (
            e.op == "state"
            and e.ref.option is None
            and not e.after
            and e.data
            and counts[ref.item] == 1
            and ref.item not in account.projects
            and not along.intersection(e.data)
            and not any(iter_refs(e.data))
            and "rule" not in indexed[ref]
        ):
            isolated.add(ref)
    return indexed, isolated, graph, along


def component(graph, project):
    """Historical union. Follow the original and new links, in either direction."""
    seen = {project}
    todo = deque([project])
    while todo:
        for neighbor in graph.get(todo.popleft(), ()):
            if neighbor not in seen:
                seen.add(neighbor)
                todo.append(neighbor)
    return seen


def lookup(conn, *, item=None, reference=None, option=None, property=None, at=None):
    """Return direct consumers and historical candidates, never a finding."""
    keys = []
    if item is not None:
        keys.append("item:" + item)
    if reference is not None:
        if not isinstance(reference, Quad):
            raise TypeError("reference must be a Quad")
        keys.append(_exact(reference))
    if option is not None:
        keys.append("line:" + option)
    if property is not None:
        keys.extend(p + property for p in ("property:", "input:", "output:", "along:"))
    if not keys:
        raise ValueError("Supply an item, reference, option or property")
    sql = """SELECT item_id,context_id,source_id,option_id,admission,receipt->>'at',dep_keys
           FROM assertions WHERE admission IS NOT NULL AND dep_keys && %s::text[]"""
    args = [keys]
    if at is not None:
        sql += " AND ((receipt->>'at')::numeric <= %s OR 'retimed'=ANY(dep_keys))"
        args.append(at)
    rows = conn.execute(sql + " ORDER BY admission", args)
    result = []
    for r in rows:
        earliest = next((int(k[6:]) for k in r[6] if k.startswith("since:")), int(r[5]))
        if at is None or earliest <= at:
            result.append(
                dict(
                    ref=Quad(*r[:4]),
                    admission=r[4],
                    at=int(r[5]),
                    earliest=earliest,
                    matched=sorted(set(r[6]) & set(keys)),
                )
            )
    return result


def missing(conn):
    return conn.execute("""SELECT EXISTS(SELECT FROM assertions
                            WHERE admission IS NOT NULL AND dep_keys IS NULL)""").fetchone()[
        0
    ]


def caches(conn):
    return {
        name: parse_json_text(value)
        for name, value in conn.execute(
            "SELECT id,period_cache::text FROM items WHERE period_cache IS NOT NULL"
        )
    }


def indexed_append(conn, op, args, kwargs):
    """An isolated, strictly older singleton cannot affect a later ordinary state.

    Bring back any that the new event can reference. Changes which can alter
    eligibility of earlier ticks always take the full account path.
    """
    if (
        op != "state"
        or len(args) < 2
        or type(args[1]) is not int
        or kwargs.get("after") is not None
    ):
        return None
    q, at = args[:2]
    values = args[2] if len(args) > 2 else kwargs.get("values")
    if not isinstance(q, Quad) or q.option is not None or not isinstance(values, dict):
        return None
    if any(isinstance(v, dict) and "@carry" in v for v in values.values()):
        return None
    targets = {q.item}
    for r in iter_refs(values):
        if r.get("@ref") != "item" or not isinstance(r.get("id"), str):
            return None
        targets.add(r["id"])
    if not all(isinstance(t, str) for t in targets):
        return None
    if conn.execute(
        """SELECT EXISTS(SELECT FROM assertions WHERE admission IS NOT NULL
                         AND (receipt->>'at')::numeric >= %s)""",
        (at,),
    ).fetchone()[0]:
        return None
    return list(targets)
