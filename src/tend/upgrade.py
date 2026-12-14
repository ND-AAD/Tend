"""Narrow conversion of trusted Tend dev2 exports before a fresh native restore.

The original bundle stays untouched. Attedra still verifies the converted tables,
replays every receipt and audits the entire project on restore.
"""

from copy import deepcopy

from attedra_ref import native_archive, native_wire
from attedra_ref.design import Quad
from attedra_ref.errors import WriteError
from attedra_ref.native import Account
from attedra_ref.native_codec import digest, pack, unpack
from attedra_ref.values import parse_json_text, to_json_text


def _check(ok):
    if not ok:
        raise WriteError("unverified_dev2_archive")


def _replay(rows):
    """Only an admitted statement can justify a generated row or a transfer."""
    account = Account()
    for row in sorted((r for r in rows if r[8] is not None), key=lambda r: r[8]):
        item, context, source, text, _, _, fmt, option, seq, signature = row
        ref = Quad(item, context, source, option)
        body, receipt = parse_json_text(text), parse_json_text(signature)
        stored = (fmt, body, receipt, seq)
        args, kwargs = unpack(receipt["call"])
        _check(args[0] == ref and seq == account.seq + 1)
        if receipt["wire"]:
            native_wire.insert(account, dict(ref._asdict(), values=body), receipt["at"],
                               expectation=receipt["op"] == "expectation")
        else:
            account.apply(receipt["op"], args, kwargs, stored=stored)
        _check(digest(account.rows[ref]) == digest(stored))
    return account


def _handovers(recorded, current, project):
    """Permit only an open option period passing to its matching directed period.

    Reconstruct the old shape from the new result and require exact equality,
    including every citation, change, timestamp and direct duty.
    """
    before = unpack(recorded)
    _check(digest(pack(before)) == digest(recorded))
    legacy = deepcopy(current)
    moved = 0
    for old, period in zip(before["chains"], legacy["chains"], strict=True):
        end = period["end"]
        if old["end"] is not None or not end or end["cause"] != "handed_over":
            continue
        _check(period["address"][0] == "option")
        link = (period["address"], period["begin"]["at"])
        receivers = [
            other for other in legacy["chains"]
            if other["address"] == ("directed", project)
            and other["unit"] == period["unit"]
            and other["begin"]["at"] == end["at"]
            and other["begin"]["records"] == end["records"]
            and other.get("related") == (link,)
        ]
        _check(len(receivers) == 1)
        del receivers[0]["related"]
        period["end"] = None
        moved += 1
    _check(moved and digest(pack(legacy)) == digest(recorded))
    return moved


def convert_dev2(conn, archive, trusted_digest, project):
    """Return a separately checksummed derivative for the normal restore path."""
    try:
        _check(archive["format"] == native_archive.FORMAT and digest(archive) == trusted_digest)
        converted = deepcopy(archive)
        rows = converted["tables"]["assertions"]
        account = _replay(rows)
        tags = moves = 0
        histories = []
        for row in rows:
            item, context, source, text, _, _, fmt, option, seq, signature = row
            if seq is not None or signature is not None:
                continue
            if source == "@attedra/history" and item == project:
                body = parse_json_text(text)
                histories.append((body["revision"], body, row))
            elif context.startswith("@attedra/expect/") and fmt == "0.2.0":
                expected = account.rows[Quad(item, context, source, option)]
                if expected[0] == "0.3.0":
                    _check(digest(expected[1]) == digest(parse_json_text(text)))
                    row[6] = expected[0]
                    tags += 1
        if histories:
            _, last, row = max(histories, key=lambda h: h[0])
            current = account.histories(project, method="sql")
            if digest(last["periods"]) != digest(pack(current)):
                _check(last["snapshot"] == account.head)
                moves = _handovers(last["periods"], current, project)
                # Only the latest derived revision can change. The original
                # remains in the owner's export. All admission hashes stay fixed.
                # Native exports compare jsonb::text verbatim on readback.
                body = to_json_text({**last, "periods": pack(current)})
                row[3] = conn.execute("SELECT %s::jsonb::text", (body,)).fetchone()[0]
        rows.sort(key=to_json_text)
        return converted, digest(converted), dict(carry_tags=tags, handovers=moves)
    except (KeyError, ValueError, TypeError, IndexError, AttributeError, WriteError) as exc:
        raise WriteError("unverified_dev2_archive") from exc
