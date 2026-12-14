"""Independent recursive relational evaluator for the resolved carry graph.

Only integer keys and tests cross into in-memory SQLite. SQL computes the
complete finite state relation and joins back to the original multigraph
to recover proof arcs, including alternatives entering a visited node.
"""

from collections import defaultdict
from contextlib import closing
import sqlite3


def derive(seeds, hops, node, walk):
    """Return grounded proof graphs with shortest witnesses in stable hop order."""
    places = sorted({p for _, p in seeds} | {p for h in hops for p in (h.start, h.end)})
    ids = {p: i for i, p in enumerate(places)}
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("CREATE TABLE seed(g INTEGER PRIMARY KEY, p INTEGER)")
        connection.execute(
            "CREATE TABLE hop(i INTEGER PRIMARY KEY, a INTEGER, b INTEGER, op TEXT)"
        )
        connection.executemany(
            "INSERT INTO seed VALUES (?,?)",
            ((i, ids[p]) for i, (_, p) in enumerate(seeds)),
        )
        connection.executemany(
            "INSERT INTO hop VALUES (?,?,?,?)",
            ((i, ids[h.start], ids[h.end], h.test) for i, h in enumerate(hops)),
        )
        connection.execute("CREATE INDEX next_step ON hop(a)")
        connection.execute("""
            CREATE TABLE reached AS
            WITH RECURSIVE sides(g,p,role) AS (
                SELECT g,p,'plain' FROM seed
                UNION
                SELECT g,b,CASE WHEN op='equal' THEN role ELSE op END
                FROM sides JOIN hop ON p=a
                WHERE role='plain' OR op='equal' OR op=role
            )
            SELECT g,p,role FROM sides
        """)
        states = {
            (g, p, role): node(seeds[g][0], places[p], role)
            for g, p, role in connection.execute("SELECT * FROM reached")
        }
        links = defaultdict(list)
        for g, a, role, i, b, target in connection.execute("""
            SELECT g,p,role,i,b,CASE WHEN op='equal' THEN role WHEN role='plain' THEN op
                                      WHEN op IN ('equal',role) THEN role END
            FROM reached JOIN hop ON p=a ORDER BY i
        """):
            if target is not None:
                links[states[g, a, role]].append((states[g, b, target], hops[i]))

    # Recover a display route after SQL has settled both states and arcs.
    # Layer order determines the same stable shortest witness as the queue.
    result = {}
    for g, (field, start) in enumerate(seeds):
        layer = [states[g, ids[start], "plain"]]
        distances = {layer[0]: 0}
        incoming = defaultdict(list)
        steps = 0
        while layer:
            following = []
            for source in layer:
                for dest, hop in links.get(source, ()):
                    steps += 1
                    incoming[dest].append((source, hop))
                    if dest not in distances:
                        distances[dest] = distances[source] + 1
                        following.append(dest)
            layer = following
        result[field] = walk(distances, incoming, steps)
    if len(states) != sum(len(w.distance) for w in result.values()):
        raise RuntimeError("SQL states have no finite witness")
    return result
