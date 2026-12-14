"""Versioned base wire adapter (§§2.4.5, 8.1, 10.4 and 13.1).

from_legacy and from_native return detached dictionaries for Items, Connections
and Assertions. Store the entire record, including origin_format. export_record
and import_record preserve exact decimal content. to_legacy is a consumer view
and may instead return a limitation.

These functions check wire identity and reference shapes. A store still has to
resolve references, validate writes, enforce uniqueness and maintain history.
A successful conversion says nothing about the admission of an act.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from .design import Quad, _typed
from .errors import WriteError
from .model import ACTIONS, DEFINED_VALUE_MEMBERS, OPAQUE_REFERENCE_EXTENSION
from .validate import check_ref_shape
from .values import (check_numbers, is_assertion_ref, iter_refs, normalize,
                     parse_json_text, to_json_text)

LEGACY = "0.1.0"
NATIVE = "0.2.0"
CONTROLS = frozenset({
    "declare_set", "declare_option", "declare_combination", "declare_sub_option",
    "consider", "connect", "register_selection", "track_selection", "direct_option",
    "retire_option", "assume_replacement",
})
# Declared opaque reference extension (§10.4.4). It contains JSON *text*, so a
# triple reader cannot discover option evidence as a reference to issued base.
# Consumers storing this view must prohibit removal under §10.4.4.
OPAQUE = OPAQUE_REFERENCE_EXTENSION


def quad(record: dict) -> Quad:
    """Return a native Assertion or exact reference's key, ignoring selectors."""
    if not isinstance(record, dict):
        raise WriteError("invalid_quad")
    if "option" not in record:
        raise WriteError("missing_option")
    key = Quad(record.get("item"), record.get("context"), record.get("source"), record["option"])
    if not all(isinstance(v, str) and v for v in key[:3]) or (
            key.option is not None and not (isinstance(key.option, str) and key.option)):
        raise WriteError("invalid_quad")
    return key


def _coordinate(obj: dict, origin: str, upgrade: bool) -> None:
    if upgrade:
        if "option" in obj:
            raise WriteError("format_mismatch", "A legacy triple cannot carry an option")
        obj["option"] = None
    key = quad(obj)
    if origin == LEGACY and key.option is not None:
        raise WriteError("format_mismatch", "Legacy Assertions resolve only on base")


def _distinct_refs(value: Any):
    # Callers may reuse a dictionary at several locations before JSON encoding.
    return {id(r): r for r in iter_refs(value)}.values()


def _references(value: Any, origin: str, upgrade: bool) -> None:
    for ref in _distinct_refs(value):
        check_ref_shape(ref, "wire")
        if is_assertion_ref(ref):
            _coordinate(ref, origin, upgrade)


def _exact_ref(ref: dict, origin: str) -> dict:
    if not is_assertion_ref(ref):
        raise WriteError("10.2.4", "Expected an exact Assertion reference")
    check_numbers(ref)
    out = deepcopy(ref)
    _references(out, origin, origin == LEGACY)
    return out


def from_legacy_ref(ref: dict) -> dict:
    """Convert a standalone exact reference, including a support selector."""
    return _exact_ref(ref, LEGACY)


def from_native_ref(ref: dict) -> dict:
    """Check a standalone native reference and all nested selectors."""
    return _exact_ref(ref, NATIVE)


def _convert(record: dict, origin: str, archive: bool = False) -> dict:
    if not isinstance(record, dict) or origin not in (LEGACY, NATIVE):
        raise WriteError("format_mismatch")
    if not archive and "origin_format" in record:
        raise WriteError("format_mismatch", "Only an archive can supply origin_format")
    out = deepcopy(record)
    upgrade = origin == LEGACY and not archive
    for field in ("values", "definition"):
        raw = field + "_json"
        if raw in out:
            if archive or field in out:
                raise WriteError("10.2.4", f"Unexpected {raw}")
            out[field] = parse_json_text(out.pop(raw))
    check_numbers(out)
    assertion = bool({"item", "context", "source", "option", "values"} & out.keys())
    item = bool({"id", "kind", "definition"} & out.keys())
    connection = bool({"from", "to"} & out.keys())
    if "@ref" in out or sum((assertion, item, connection)) != 1:
        raise WriteError("10.2.4", "Expected exactly one record identity")
    if "values" in out:
        _coordinate(out, origin, upgrade)
        values = out["values"]
        if not isinstance(values, dict) and not (values is None and origin == NATIVE):
            raise WriteError("10.2.4", "Invalid Assertion payload")
        if isinstance(values, dict) and "@action" in values and not isinstance(values["@action"], str):
            raise WriteError("10.2.4", "An action must be a string")
        if out["option"] is not None and isinstance(values, dict) and (
                {"@producer", "@agent", "@distribution", "@published"} & values.keys()):
            raise WriteError("invalid_issuance", "Issuance metadata belongs on base")
        if origin == NATIVE and isinstance(values, dict) and "@frame" in values:
            frame = values["@frame"]
            if not isinstance(frame, dict) or not isinstance(frame.get("design"), dict):
                raise WriteError("missing_design", "A native recorded frame needs an explicit design")
    elif assertion:
        raise WriteError("10.2.4", "An Assertion needs values")
    elif item:
        if not all(isinstance(out.get(k), str) and out[k] for k in ("id", "kind")):
            raise WriteError("10.2.4", "An Item needs a string id and kind")
        if not isinstance(out.get("definition", {}), dict):
            raise WriteError("10.2.4", "An Item definition must be an object")
    elif not all(isinstance(out.get(k), str) and out[k] for k in ("from", "to")):
        raise WriteError("10.2.4", "A Connection needs two Item ids")
    _references(out, origin, upgrade)
    out["origin_format"] = origin
    return out


def from_legacy(record: dict) -> dict:
    """Lift a 0.1.0 wire record to base. Only typed references are rewritten."""
    return _convert(record, LEGACY)


def from_native(record: dict) -> dict:
    """Check a 0.2.0 record, requiring explicit options even in nested references."""
    return _convert(record, NATIVE)


def _checked(record: dict) -> dict:
    return _convert(record, record.get("origin_format") if isinstance(record, dict) else None, archive=True)


def export_record(record: dict) -> str:
    """Export a converted record, with its original semantics and all four coordinates."""
    return to_json_text(_checked(record))


def import_record(text: str) -> dict:
    """Restore a converted record from a trusted archive, without upgrading its origin."""
    return _checked(parse_json_text(text))


def dependencies(record: dict) -> frozenset[Quad]:
    """Every referenced Assertion identity, including those in Item definitions."""
    return frozenset(quad(r) for r in iter_refs(_checked(record)) if is_assertion_ref(r))


def replay_status(existing: dict, incoming: dict) -> str:
    """Compare two converted Assertions before time-dependent admission (§13.1)."""
    previous, new = _checked(existing), _checked(incoming)
    if quad(previous) != quad(new):
        return "distinct"
    if previous["origin_format"] != new["origin_format"]:
        return "format_mismatch"
    if _typed(normalize(previous["values"])) != _typed(normalize(new["values"])):
        return "occupied"
    return "replayed"


def control_action(record: dict) -> str | None:
    """Return a recognized §13 action name. A legacy namesake has no control effect."""
    action = (record.get("values") or {}).get("@action")
    return action if record["origin_format"] == NATIVE and action in CONTROLS else None


def _unsupported(value: Any) -> bool:
    if isinstance(value, list):
        return any(map(_unsupported, value))
    if isinstance(value, dict):
        return any((k.startswith("@") and k not in DEFINED_VALUE_MEMBERS)
                   or (k == "@action" and isinstance(v, str) and v not in ACTIONS)
                   or _unsupported(v) for k, v in value.items())
    return False


def _project_control(values: dict, action: str) -> dict:
    # Preserve complete native evidence outside the legacy reference grammar.
    result = {"@action": action, OPAQUE: to_json_text(values)}
    if action == "direct_option":
        targets = values.get("@targets")
        if not isinstance(targets, list) or not all(map(is_assertion_ref, targets)):
            raise WriteError("10.2.4", "A directive supports exact expectations")
        if not targets:
            return result
        result.update({"@action": "establish", "@targets": targets})
        for member in ("@party", "@issuance", "@effective", "@after"):
            if member in values:
                result[member] = values[member]
        # Ordinary supporting artifacts are useful on the projected establishment.
        # The original ordered basis, including option quads, remains in OPAQUE.
        artifacts = [r for r in values.get("@basis", ()) if isinstance(r, dict) and r.get("@ref") == "artifact"]
        if artifacts:
            result["@basis"] = artifacts
    return result


def _project(record: dict, blocked: set[Quad], pending: set[Quad]) -> dict:
    out = _checked(record)
    native = out["origin_format"] == NATIVE
    action = control_action(out)
    del out["origin_format"]
    if "values" in out:
        key = quad(out)
        if key.option is not None or out["values"] is None:
            blocked.add(key)
        elif action:
            out["values"] = _project_control(out["values"], action)
        elif native and isinstance(frame := out["values"].get("@frame"), dict) and "design" in frame:
            if frame["design"] != {"mode": "base"}:
                blocked.add(key)
            else:
                del frame["design"]
        del out["option"]
    for ref in _distinct_refs(out):
        if is_assertion_ref(ref):
            target = quad(ref)
            if native:
                pending.add(target)
            del ref["option"]
    return out


def to_legacy(record: dict, *, index: Mapping[Quad, dict] | None = None) -> dict:
    """Return {record, unsupported} or {limitation, records} without partial results.

    Supply a quad-keyed index of converted records for references exposed from
    native data. Without evidence that each target is representable, the view
    fails closed. Legacy-origin records already have triple-only semantics.
    The unsupported flag identifies records containing extension content.
    """
    pending, blocked, checked = set(), set(), set()
    out = _project(record, blocked, pending)
    while pending:
        target = pending.pop()
        if target in checked:
            continue
        checked.add(target)
        linked = index.get(target) if index is not None else None
        if target.option is not None or linked is None or quad(linked) != target:
            blocked.add(target)
        else:
            _project(linked, blocked, pending)
    if blocked:
        return {"limitation": "legacy_unrepresentable",
                "records": [{"@ref": "assertion", **k._asdict()} for k in sorted(blocked, key=repr)]}
    return {"record": out, "unsupported": _unsupported(out)}
