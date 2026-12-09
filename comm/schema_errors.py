"""A jsonschema violation as text that never repeats the offending value.

jsonschema's own ``message`` (and ``str()`` of its error) quotes the instance:
``"482913 is not of type 'string', 'null'"``. Payloads carry one-time codes,
phone numbers and tokens, so that text must not reach an exception, a log line
or an error sent back to a caller. :func:`describe_schema_error` builds the
text from the instance path (key names and indices) and the violated rule as
the schema states it; the instance itself is never formatted.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Tuple

__all__ = ["describe_schema_error"]


def _path(root: str, parts: Iterable[Any]) -> str:
    out = root
    for part in parts:
        if isinstance(part, int) and not isinstance(part, bool):
            out += f"[{part}]"
        else:
            out += f".{part}"
    return out


def _types(value: Any) -> str:
    names = [value] if isinstance(value, str) else list(value or ())
    return " or ".join(str(n) for n in names)


def _unexpected(error) -> list:
    """Property names (never values) an ``additionalProperties: false`` refused."""
    instance = error.instance if isinstance(error.instance, dict) else {}
    schema = error.schema if isinstance(error.schema, dict) else {}
    known = set(schema.get("properties") or ())
    patterns = list(schema.get("patternProperties") or ())
    extras = []
    for key in instance:
        if key in known:
            continue
        if any(re.search(p, key) for p in patterns if isinstance(p, str)):
            continue
        extras.append(key)
    return sorted(extras, key=str)


def _missing(error) -> list:
    instance = error.instance if isinstance(error.instance, dict) else {}
    wanted = error.validator_value if isinstance(error.validator_value, list) else []
    return [name for name in wanted if name not in instance]


def _rule(error) -> str:
    rule = error.validator
    value = error.validator_value
    if rule == "type":
        return f"expected type {_types(value)}"
    if rule == "enum":
        return "is not one of the allowed values"
    if rule == "const":
        return "is not the allowed constant"
    if rule == "pattern":
        return f"does not match pattern {value!r}"
    if rule == "format":
        return f"is not a valid {value}"
    if rule == "minLength":
        return f"is shorter than {value} characters"
    if rule == "maxLength":
        return f"is longer than {value} characters"
    if rule == "minimum":
        return f"is less than the minimum of {value}"
    if rule == "maximum":
        return f"is greater than the maximum of {value}"
    if rule == "exclusiveMinimum":
        return f"is not greater than {value}"
    if rule == "exclusiveMaximum":
        return f"is not less than {value}"
    if rule == "multipleOf":
        return f"is not a multiple of {value}"
    if rule == "required":
        missing = _missing(error)
        if len(missing) == 1:
            return f"{missing[0]!r} is a required property"
        if missing:
            return "missing required properties " + ", ".join(repr(m) for m in missing)
        return "is missing a required property"
    if rule == "additionalProperties":
        extras = _unexpected(error)
        if len(extras) == 1:
            return f"unexpected property {extras[0]!r}"
        if extras:
            return "unexpected properties " + ", ".join(repr(e) for e in extras)
        return "has properties the schema does not allow"
    if rule in ("anyOf", "oneOf"):
        if rule == "oneOf" and isinstance(value, list) and not error.context:
            return "matches more than one of the oneOf alternatives"
        return f"matches none of the {rule} alternatives"
    if rule == "not":
        return "matches a schema it must not match"
    if rule is None and error.schema is False:
        return "is not allowed here (false schema)"
    if rule == "uniqueItems":
        return "items are not unique"
    if rule == "minItems":
        return f"has fewer than {value} items"
    if rule == "maxItems":
        return f"has more than {value} items"
    if rule in ("items", "additionalItems", "unevaluatedItems"):
        return "has more items than allowed"
    if rule in ("contains", "minContains"):
        return "has too few items matching the contains rule"
    if rule == "maxContains":
        return "has too many items matching the contains rule"
    if rule == "minProperties":
        return f"has fewer than {value} properties"
    if rule == "maxProperties":
        return f"has more than {value} properties"
    if rule == "propertyNames":
        return "has a property name the schema does not allow"
    if rule in ("dependentRequired", "dependencies"):
        return "is missing a property another property requires"
    if rule == "unevaluatedProperties":
        return "has properties the schema does not allow"
    return f"violates the {rule!r} rule"


def describe_schema_error(error, root: str = "payload") -> Tuple[str, str]:
    """``(path, rule)`` for a ``jsonschema.ValidationError``, value-free.

    *path* is *root* followed by the instance path (``payload.items[2].code``);
    *rule* names the violated keyword with the schema's own bound
    (``expected type string or null``, ``is longer than 6 characters``).
    """
    path = _path(root, getattr(error, "absolute_path", None) or getattr(error, "path", ()))
    try:
        rule = _rule(error)
    except Exception:  # an error shape this module does not know: name the keyword only
        rule = f"violates the {getattr(error, 'validator', '?')!r} rule"
    return path, rule
