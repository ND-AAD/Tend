"""Rebuildable, bounded project checkpoints. No cache data enters an archive.

The authoritative comparison is still replay from immutable admissions. A
checkpoint describes the complete period state at one *effective* boundary.
It is usable only with the admission head from which it was produced.
"""

from hashlib import sha256
import json

from . import chain_history, dependencies, design_history
from .design import Quad
from .native_codec import pack, unpack

# Earlier periods can differ in whole-issue order and ownership after adoption.
VERSION = 5
LIMIT = 8
KINDS = ("direct", "chains")


def fingerprint(value):
    return sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def valid(cache, head, project):
    return (
        isinstance(cache, dict)
        and cache.get("version") == VERSION
        and cache.get("project") == project
        and cache.get("head") == head
        and cache.get("digest")
        == fingerprint({k: v for k, v in cache.items() if k != "digest"})
    )


def _save_cache(head, streams, project):
    bucket = {}
    schedule = {}
    for kind, checkpoints in streams.items():
        schedule[kind] = []
        for tick, entry in sorted(checkpoints.items()):
            key = fingerprint(entry)
            bucket[key] = entry
            schedule[kind].append([tick, key])
    result = dict(
        version=VERSION, head=head, project=project, points=schedule, states=bucket
    )
    result["digest"] = fingerprint(result)
    return result


def _points(cache, kind):
    return (
        {tick: cache["states"][key] for tick, key in cache["points"][kind]}
        if cache
        else {}
    )


def _thin(ticks):
    """Keep recent cuts and well-separated earlier ones, with bounded storage."""
    ticks = sorted(ticks)
    if len(ticks) <= LIMIT:
        return set(ticks)
    return set(ticks[-3:]) | {
        ticks[i * (len(ticks) - 4) // (LIMIT - 4)] for i in range(LIMIT - 3)
    }


def _boundary(a, changed):
    # A correction edits the target's effective occurrence. All old effective
    # dates are possible invalidators, even if the latest one erased the target.
    dates = [a.rows[q][2]["at"] for q in changed]
    corrections = {q: e for q, e in a.design._events.items() if e.op == "correct"}
    targets = {corrections[q].data["target"] for q in changed if q in corrections}
    if targets:
        dates.extend(a.design._events[t].at for t in targets)
        dates.extend(
            e.data["effective"]
            for e in corrections.values()
            if e.data["target"] in targets
        )
    return min(dates)


def _convergence(design, changed):
    """Proof of no lasting state effect for one superseded literal backfill.

    Never rely on equality of findings alone. Restrict the shortcut to ordinary
    base state histories without orders, options, duties, controls or requests.
    Every inserted field must be replaced by a strictly later statement.
    """
    if len(changed) != 1:
        return None
    event = design._events.get(changed[0])
    if not event or event.op != "state" or not event.data or event.ref.option:
        return None
    if any(
        e.op not in ("state", "issue", "connection") or e.after or e.ref.option
        for e in design._events.values()
    ):
        return None
    dates = {}
    for e in design._events.values():
        if (
            e.op == "state"
            and e.ref.item == event.ref.item
            and e.ref.source == event.ref.source
        ):
            if not e.data:
                return None
            if e.at > event.at:
                for name in event.data.keys() & e.data.keys():
                    dates[name] = min(e.at, dates.get(name, e.at))
    return max(dates.values()) if len(dates) == len(event.data) else None


def _sweep(a, project, kind, old, earliest, convergence, skip, stats):
    """Revisit an inclusive suffix. Restore the prior tail only with a proof."""
    if skip and old:
        stats.update(strategy="unaffected", evaluated=0)
        return old, old[max(old)]
    prefix = {
        t: entry for t, entry in old.items() if earliest is not None and t < earliest
    }
    cut = max(prefix, default=None)
    seed = unpack(prefix[cut]) if cut is not None else None
    start = cut + 1 if cut is not None else None
    # Only materialize a bounded selection of the intermediate checkpoints.
    ticks = {
        e.at
        for e in a.design._account.values()
        if (
            kind == "chains"
            or e.op not in ("correct", "issue", "distribute", "register")
        )
        and (cut is None or e.at > cut)
    }
    keep = _thin(ticks | prefix.keys())
    if cut is not None:
        keep.add(cut)
    points = {k: v for k, v in prefix.items() if k in keep}
    stats.update(
        strategy="resume" if cut is not None else "full", seed=cut, evaluated=0
    )

    def save(t, periods):
        stats["evaluated"] += 1
        if t in keep:
            points[t] = pack(periods)

    def stop(t, periods):
        if (
            convergence is None
            or t < convergence
            or t not in old
            or t >= max(old)
            or fingerprint(pack(periods)) != fingerprint(old[t])
        ):
            return False
        stats["converged"] = t
        points.update({k: v for k, v in old.items() if k >= t})
        return True

    sweep = (
        chain_history.incremental if kind == "chains" else design_history.incremental
    )
    result = sweep(a.design, project, start=start, seed=seed, save=save, stop=stop)
    value = old[max(old)] if "converged" in stats else pack(result)
    return {k: points[k] for k in _thin(points)}, value


def evaluate(a):
    """Generate histories and derivative indexes together under the writer lock."""
    keys, isolated, graph, along = dependencies.describe(a)
    changed = [Quad(*r[:4]) for r in a.pending if r[6] is not None]
    earliest = _boundary(a, changed) if changed else None
    convergence = _convergence(a.design, changed) if changed else None
    stats = a.metrics
    stats.update(
        first_affected=earliest, projects={}, evaluated_ticks=0, checkpoint_count=0
    )
    a.indexed = keys
    a.isolated = isolated
    histories = {}
    for project in sorted(a.projects):
        old = a.checkpoints.get(project) if a.incremental else None
        results = {}
        new = {}
        info = stats["projects"][project] = {}
        connected = dependencies.component(graph, project)
        for kind in KINDS:
            details = info[kind] = {}
            if kind == "chains" and not a.carries:
                results[kind] = ()
                new[kind] = {}
                details.update(strategy="no_rules", evaluated=0)
                continue
            # Isolated leaf facts cannot meet an existing source or control.
            # A plain append outside the historical component of a project
            # cannot affect its carried comparisons. Direct work is account-wide.
            untouched = (
                a.clean_append
                and len(changed) == 1
                and (
                    changed[0] in isolated
                    or (
                        kind == "chains"
                        and changed[0].item not in connected
                        and not along.intersection(a.rows[changed[0]][1])
                        and not a.may_change_control
                    )
                )
            )
            points, value = _sweep(
                a,
                project,
                kind,
                _points(old, kind),
                earliest,
                convergence,
                untouched,
                details,
            )
            new[kind] = points
            results[kind] = unpack(value)
            stats["evaluated_ticks"] += details["evaluated"]
            stats["checkpoint_count"] += len(points)
        histories[project] = results
        a.updated[project] = _save_cache(a.head, new, project)
    return histories


def persist(conn, a):
    """Write only new or reclassified rows and the bounded project caches."""
    updates = []
    for ref, keys in a.indexed.items():
        pair = (keys, ref in a.isolated)
        if a.stored_index.get(ref) != pair:
            updates.append((*pair, a.rows[ref][3]))
    if updates:
        # One trip for a batch, including any formerly isolated receiver
        # whose first incoming link, carry rule or competing source just arrived.
        conn.execute(
            """UPDATE assertions a SET dep_keys=r.keys, isolated=r.isolated
                        FROM jsonb_to_recordset(%s::jsonb) AS r(keys text[],isolated boolean,seq bigint)
                        WHERE a.admission=r.seq""",
            (
                json.dumps(
                    [
                        dict(keys=keys, isolated=flag, seq=seq)
                        for keys, flag, seq in updates
                    ]
                ),
            ),
        )
    for project, cache in a.updated.items():
        conn.execute(
            "UPDATE items SET period_cache=%s::jsonb WHERE id=%s",
            (json.dumps(cache, ensure_ascii=False, separators=(",", ":")), project),
        )
    a.metrics["index_rows_written"] = len(updates)


def reindex(conn, a):
    """Refresh physical accelerators without creating a new model event."""
    a.checkpoints = {}
    a.clean_append = False
    a.stored_index = {}
    a.updated = {}
    evaluate(a)
    conn.execute("UPDATE items SET period_cache=NULL WHERE period_cache IS NOT NULL")
    persist(conn, a)


def account_at_head(cache):
    result = {}
    for kind in KINDS:
        checkpoints = _points(cache, kind)
        result[kind] = unpack(checkpoints[max(checkpoints)]) if checkpoints else ()
    return result
