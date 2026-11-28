"""Strict, bounded wire data. Unknown keys and ambiguous JSON are rejected."""

import hashlib
import json
import re
from decimal import Decimal

from .errors import ConnectorError

MAX_MESSAGE = 2 * 1024 * 1024
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
NUMBER = re.compile(r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,6})?\Z")
SIGNED = re.compile(r"-?(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,6})?\Z")


def fail(code="INVALID_REQUEST"):
    raise ConnectorError(code)


def fields(obj, required, optional=()):
    if not isinstance(obj, dict) or set(obj) - set(required) - set(optional):
        fail()
    if not set(required) <= set(obj):
        fail()
    return obj


def identifier(value):
    if not isinstance(value, str) or not ID.fullmatch(value) or value in {".", ".."}:
        fail()
    return value


def text(value, *, empty=False, limit=200):
    # Delimiters are forbidden even in fields not currently rendered into DocImp INI.
    if not isinstance(value, str) or len(value) > limit or (not empty and not value):
        fail()
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError:
        fail()
    if value != value.strip() or any(ord(c) < 32 or ord(c) == 127 or c in ";[]=\\" for c in value):
        fail()
    return value


def integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        fail()
    return value


def decimal(value, *, positive=False, signed=False):
    # JSON floats are never accepted as financial inputs. Signed only where a storno needs it.
    if not isinstance(value, str) or not (SIGNED if signed else NUMBER).fullmatch(value):
        fail()
    d = Decimal(value)
    if positive and d <= 0:
        fail()
    return format(d.normalize(), "f")


def canonical(obj):
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def digest(obj):
    return hashlib.sha256(canonical(obj).encode()).hexdigest()


def loads(data):
    if not isinstance(data, (str, bytes)) or len(data) > MAX_MESSAGE:
        fail("MESSAGE_TOO_LARGE")

    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                fail("DUPLICATE_JSON_KEY")
            out[key] = value
        return out

    try:
        return json.loads(data, object_pairs_hook=pairs, parse_constant=lambda _: fail())
    except (ValueError, UnicodeError, RecursionError):
        fail()
