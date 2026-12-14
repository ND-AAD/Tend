"""Tend's correspondence projection uses Attedra's base SQL Session.

Only results of that Session can be treated as compact legacy references. Incoming
structured references must identify their design explicitly, including on selectors.
"""
from __future__ import annotations

from attedra_ref import adapter
from attedra_ref.errors import WriteError
from attedra_ref.values import compact, compact_id, compact_ref, parse_compact, ref_triple, to_json_text


def _check_base(ref: dict) -> None:
    """Only whole base expectations may be the target of a support selector."""
    target = ref.get("support")
    if target is not None and ("support" in target or "property" in target):
        raise WriteError("legacy_unrepresentable")
    for address in (ref, target):
        if address is not None and (address["option"] is not None or not all(map(compact_id, ref_triple(address)))):
            raise WriteError("legacy_unrepresentable")


def base_ref(compact: str) -> dict:
    """Lift a compact Assertion reference returned by the base Session."""
    ref = adapter.from_legacy_ref(parse_compact(compact))
    _check_base(ref)
    return ref


def resolve(session, ref: dict) -> dict | None:
    """Read the exact recorded Assertion for a Tend citation, preserving its origin.

    Reject selectors or identities that cannot round-trip through the compact
    grammar. In particular, never silently resolve an option against base.
    """
    ref = adapter.from_native_ref(ref)
    _check_base(ref)
    key = compact_ref(ref)
    if base_ref(key) != ref:
        raise WriteError("legacy_unrepresentable")
    # The Session accepts only whole records. Verify the original selectors
    # against the recorded body and, for support, the referenced expectation.
    result = session.read("exact", {"ref": compact(ref_triple(ref))})
    if result["status"] != "found":
        return None

    # Session returns round-trippable floats for short decimals. Re-enter via the
    # exact JSON parser so conversion also works for non-integral numeric values.
    record = adapter.from_legacy({
        "item": ref["item"], "context": ref["context"], "source": ref["source"],
        "values_json": to_json_text(result["values"]),
        **{k: result[k] for k in ("recorded_at", "recorded_by") if k in result},
    })
    values = record["values"]
    if "support" in ref:
        # Tend's only supports are establishment acts targeting whole expectations.
        target = ref["support"]
        if values.get("@action") != "establish" or target not in values.get("@targets", []):
            return None
        if "property" in ref and resolve(session, {**target, "property": ref["property"]}) is None:
            return None
    elif "property" in ref and ref["property"] not in values:
        # The Session's exact read only checks the triple.
        return None
    return record
