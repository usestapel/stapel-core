"""A jsonschema violation as text that never repeats the offending value.

jsonschema's own ``message`` (and ``str()`` of its error) quotes the instance:
``"482913 is not of type 'string', 'null'"``. Payloads carry one-time codes,
phone numbers and tokens, so that text must not reach an exception, a log line
or an error sent back to a caller. :func:`describe_schema_error` builds the
text from the instance path and the violated rule as the schema states it;
the instance itself is never formatted.

Property names are caller data too (a map keyed by phone number or token), so
only names the schema declares (``properties``, ``required``,
``dependentRequired``) are ever written out: an undeclared key in a path is
``<key>``, and properties the schema did not expect are counted, not named.
Every name and pattern is length-capped, so the text stays a few hundred
characters whatever the payload.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Tuple

__all__ = ["describe_schema_error"]

#: Longest schema-declared name or pattern written out; a longer one is
#: replaced whole, never cut.
MAX_NAME = 64

#: Path segments kept around the elision of a deeper path.
_HEAD, _TAIL = 2, 4

_PLACEHOLDER = "<key>"


def _declared_names(schema: Any) -> frozenset:
    """Every property name *schema* declares, at any depth."""
    names: set = set()
    stack = [schema]
    seen: set = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, dict):
            props = node.get("properties")
            if isinstance(props, dict):
                names.update(k for k in props if isinstance(k, str))
            for key in ("required",):
                if isinstance(node.get(key), list):
                    names.update(n for n in node[key] if isinstance(n, str))
            for key in ("dependentRequired", "dependencies"):
                deps = node.get(key)
                if isinstance(deps, dict):
                    for k, v in deps.items():
                        if isinstance(k, str):
                            names.add(k)
                        if isinstance(v, list):
                            names.update(n for n in v if isinstance(n, str))
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return frozenset(names)


def _quoted(name: Any, declared: frozenset) -> str:
    if isinstance(name, str) and name in declared and len(name) <= MAX_NAME:
        return repr(name)
    return "a property"


def _segment(part: Any, declared: frozenset) -> str:
    if isinstance(part, int) and not isinstance(part, bool):
        return f"[{part}]"
    if isinstance(part, str) and part in declared and len(part) <= MAX_NAME:
        return f".{part}"
    return f".{_PLACEHOLDER}"


def _path(root: str, parts: Iterable[Any], declared: frozenset = frozenset()) -> str:
    segments = [_segment(part, declared) for part in parts]
    if len(segments) > _HEAD + _TAIL + 1:
        segments = [*segments[:_HEAD], ".…", *segments[-_TAIL:]]
    return root + "".join(segments)


def _types(value: Any) -> str:
    names = [value] if isinstance(value, str) else list(value or ())
    return " or ".join(str(n) for n in names)


def _unexpected_count(error) -> int:
    """How many properties an ``additionalProperties: false`` refused."""
    instance = error.instance if isinstance(error.instance, dict) else {}
    schema = error.schema if isinstance(error.schema, dict) else {}
    known = set(schema.get("properties") or ())
    patterns = list(schema.get("patternProperties") or ())
    count = 0
    for key in instance:
        if key in known:
            continue
        if isinstance(key, str) and any(
            re.search(p, key) for p in patterns if isinstance(p, str)
        ):
            continue
        count += 1
    return count


def _unexpected(count: int) -> str:
    if count == 1:
        return "1 unexpected property"
    if count > 1:
        return f"{count} unexpected properties"
    return "has properties the schema does not allow"


def _pattern(value: Any) -> str:
    if isinstance(value, str) and len(value) <= MAX_NAME:
        return f"does not match pattern {value!r}"
    return "does not match the schema's pattern"


def _missing(error) -> list:
    instance = error.instance if isinstance(error.instance, dict) else {}
    wanted = error.validator_value if isinstance(error.validator_value, list) else []
    return [name for name in wanted if name not in instance]


def _rule(error, declared: frozenset = frozenset()) -> str:
    rule = error.validator
    value = error.validator_value
    if "propertyNames" in list(getattr(error, "relative_schema_path", ()) or ()):
        return "has a property name the schema does not allow"
    if rule == "type":
        return f"expected type {_types(value)}"
    if rule == "enum":
        return "is not one of the allowed values"
    if rule == "const":
        return "is not the allowed constant"
    if rule == "pattern":
        return _pattern(value)
    if rule == "format":
        return f"is not a valid {value}" if isinstance(value, str) and len(value) <= MAX_NAME \
            else "is not in the schema's format"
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
        missing = [_quoted(m, declared) for m in _missing(error)]
        if len(missing) == 1:
            return f"{missing[0]} is a required property"
        if missing:
            shown = ", ".join(missing[:5])
            more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
            return f"missing required properties {shown}{more}"
        return "is missing a required property"
    if rule == "additionalProperties":
        return _unexpected(_unexpected_count(error))
    if rule in ("anyOf", "oneOf"):
        if rule == "oneOf" and isinstance(value, list) and not error.context:
            return "matches more than one of the oneOf alternatives"
        return f"matches none of the {rule} alternatives"
    if rule == "not":
        return "matches a schema it must not match"
    if rule is None and error.schema is False:
        return "is not allowed (false schema)"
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
        return "has properties the schema does not evaluate"
    return f"violates the {_keyword(rule)} rule"


def _keyword(rule: Any) -> str:
    if isinstance(rule, str) and len(rule) <= MAX_NAME:
        return repr(rule)
    return "schema's"


def _false_schema_key(error, schema: Any) -> list:
    """The declared property a ``false`` subschema refused, when one fits.

    jsonschema reports a ``properties: {name: false}`` refusal at the parent
    object without the name; the schema path still leads to the
    ``properties`` mapping, and a single ``false`` entry in it is the one.
    """
    node = schema
    for step in getattr(error, "absolute_schema_path", ()) or ():
        if isinstance(node, dict) and step in node:
            node = node[step]
        elif isinstance(node, list) and isinstance(step, int) and step < len(node):
            node = node[step]
        else:
            return []
    if not isinstance(node, dict):
        return []
    refused = [k for k, v in node.items() if v is False]
    return refused if len(refused) == 1 else []


def describe_schema_error(error, root: str = "payload", schema: Any = None) -> Tuple[str, str]:
    """``(path, rule)`` for a ``jsonschema.ValidationError``, value-free.

    *path* is *root* followed by the instance path (``payload.items[2].code``),
    where a key the root *schema* does not declare reads ``<key>`` (every key
    does when *schema* is not given). *rule* names the violated keyword with
    the schema's own bound (``expected type string or null``, ``is longer than
    6 characters``). Both stay short whatever the payload.
    """
    declared = _declared_names(schema) if schema is not None else frozenset()
    parts = list(getattr(error, "absolute_path", None) or getattr(error, "path", ()) or ())
    try:
        if getattr(error, "validator", None) is None and getattr(error, "schema", None) is False:
            parts += _false_schema_key(error, schema)
        rule = _rule(error, declared)
    except Exception:  # an error shape this module does not know: name the keyword only
        rule = f"violates the {_keyword(getattr(error, 'validator', None))} rule"
    return _path(root, parts, declared), rule
