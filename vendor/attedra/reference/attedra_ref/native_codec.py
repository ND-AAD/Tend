"""Lossless JSON receipt encoding. Only explicitly allowed inert types can be built."""

from dataclasses import fields, is_dataclass
from decimal import Decimal
from hashlib import sha256
from .design import Decision, Event, Field, Need, Position, Quad, Selector
from .errors import WriteError
from .values import to_json_text

TYPES = {
    c.__name__: c for c in (Decision, Event, Field, Need, Position, Quad, Selector)
}


def pack(obj):
    if isinstance(obj, Decimal):
        # jsonb writes exponent notation as fixed point and erases signed zero.
        # Preserve numeric value exactly without rounding to the Decimal context.
        if obj == obj.to_integral_value():
            return int(obj)
        return ["decimal", format(obj, "f").rstrip("0")]
    if isinstance(obj, dict):
        return [
            "map",
            sorted(
                [[pack(k), pack(v)] for k, v in obj.items()],
                key=lambda p: to_json_text(p[0]),
            ),
        ]
    if isinstance(obj, (set, frozenset)):
        return ["set", sorted((pack(v) for v in obj), key=to_json_text)]
    if is_dataclass(obj):
        return [type(obj).__name__, [pack(getattr(obj, f.name)) for f in fields(obj)]]
    if isinstance(obj, (list, tuple)):
        return [type(obj).__name__, [pack(v) for v in obj]]
    if obj is None or type(obj) in (str, int, bool):
        return obj
    raise WriteError("unsupported_receipt_type", type(obj).__name__)


def unpack(x):
    if not isinstance(x, list):
        return x
    tag, data = x
    if tag == "decimal":
        return Decimal(data)
    if tag == "map":
        return {unpack(k): unpack(v) for k, v in data}
    values = [unpack(v) for v in data]
    if tag == "list":
        return values
    if tag == "tuple":
        return tuple(values)
    if tag == "set":
        return frozenset(values)
    if tag not in TYPES:
        raise WriteError("admission_unverified")
    return TYPES[tag](*values)


def digest(value):
    return sha256(to_json_text(pack(value)).encode()).hexdigest()
