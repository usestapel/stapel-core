"""A schema violation names the field and the rule, never the value.

A comm payload carries one-time codes and phone numbers; the gateway's verb
arguments come from untrusted containers. jsonschema's own messages repeat the
offending value ("482913 is not of type 'string', 'null'"), so a refusal put
the code into the caller's exception, the server's ``logger.exception`` and
the error the server sends back. Every kind of rule that echoes its instance
is driven here with a recognisable secret, and the secret must appear in no
string, argument, attribute, chained exception or log record.
"""
from __future__ import annotations

import logging
import traceback

import jsonschema
import pytest
from django.test import override_settings
from rest_framework.test import APIRequestFactory

from stapel_core.comm import call, register_function
from stapel_core.comm.exceptions import SchemaValidationError
from stapel_core.comm.registry import _validate, function_registry

SECRET = "482913"
NUM = 482913


def obj(prop_schema, **extra):
    return {"type": "object", "properties": {"code": prop_schema}, **extra}


#: (case, schema, payload, expected path, expected rule text)
CASES = [
    ("type", obj({"type": ["string", "null"]}), {"code": NUM},
     "payload.code", "expected type string or null"),
    ("enum", obj({"enum": ["sms", "call"]}), {"code": SECRET},
     "payload.code", "is not one of the allowed values"),
    ("const", obj({"const": "sms"}), {"code": SECRET},
     "payload.code", "is not the allowed constant"),
    ("pattern", obj({"type": "string", "pattern": "^[a-z]+$"}), {"code": SECRET},
     "payload.code", "does not match pattern '^[a-z]+$'"),
    ("minLength", obj({"type": "string", "minLength": 10}), {"code": SECRET},
     "payload.code", "is shorter than 10 characters"),
    ("maxLength", obj({"type": "string", "maxLength": 2}), {"code": SECRET},
     "payload.code", "is longer than 2 characters"),
    ("minimum", obj({"type": "integer", "minimum": 10**9}), {"code": NUM},
     "payload.code", "is less than the minimum of 1000000000"),
    ("maximum", obj({"type": "integer", "maximum": 10}), {"code": NUM},
     "payload.code", "is greater than the maximum of 10"),
    ("exclusiveMinimum", obj({"type": "integer", "exclusiveMinimum": 10**9}), {"code": NUM},
     "payload.code", "is not greater than 1000000000"),
    ("exclusiveMaximum", obj({"type": "integer", "exclusiveMaximum": 10}), {"code": NUM},
     "payload.code", "is not less than 10"),
    ("multipleOf", obj({"type": "integer", "multipleOf": 2}), {"code": NUM},
     "payload.code", "is not a multiple of 2"),
    ("required", {"type": "object", "required": ["phone"]}, {"code": SECRET},
     "payload", "'phone' is a required property"),
    ("additionalProperties", {"type": "object", "properties": {}, "additionalProperties": False},
     {"code": SECRET}, "payload", "1 unexpected property"),
    ("additionalProperties with patterns",
     {"type": "object", "properties": {"id": {}}, "patternProperties": {"^x-": {}},
      "additionalProperties": False},
     {"id": 1, "x-trace": SECRET, "code": SECRET, "phone": SECRET}, "payload",
     "2 unexpected properties"),
    ("required, several missing", {"type": "object", "required": ["phone", "email", "code"]},
     {"code": SECRET}, "payload", "missing required properties 'phone', 'email'"),
    ("anyOf", obj({"anyOf": [{"type": "string", "maxLength": 2}, {"type": "null"}]}),
     {"code": SECRET}, "payload.code", "is longer than 2 characters"),
    ("anyOf, no closest alternative", obj({"anyOf": [{"type": "integer"}, {"type": "null"}]}),
     {"code": SECRET}, "payload.code", "matches none of the anyOf alternatives"),
    ("oneOf, two match", obj({"oneOf": [{"type": "string"}, {"type": "string", "minLength": 1}]}),
     {"code": SECRET}, "payload.code", "matches more than one of the oneOf alternatives"),
    ("oneOf, none match", obj({"oneOf": [{"type": "integer"}, {"type": "null"}]}),
     {"code": SECRET}, "payload.code", "matches none of the oneOf alternatives"),
    ("not", obj({"not": {"type": "string"}}), {"code": SECRET},
     "payload.code", "matches a schema it must not match"),
    ("false schema", obj(False), {"code": SECRET},
     "payload.code", "is not allowed (false schema)"),
    ("uniqueItems", obj({"type": "array", "uniqueItems": True}), {"code": [SECRET, SECRET]},
     "payload.code", "items are not unique"),
    ("minItems", obj({"type": "array", "minItems": 3}), {"code": [SECRET]},
     "payload.code", "has fewer than 3 items"),
    ("maxItems", obj({"type": "array", "maxItems": 0}), {"code": [SECRET]},
     "payload.code", "has more than 0 items"),
    ("items", obj({"type": "array", "prefixItems": [{"type": "string"}], "items": False}),
     {"code": ["a", SECRET]}, "payload.code", "has more items than allowed"),
    ("contains", obj({"type": "array", "contains": {"const": "x"}}), {"code": [SECRET]},
     "payload.code", "has too few items matching the contains rule"),
    ("maxProperties", obj({"type": "object", "maxProperties": 0}), {"code": {"a": SECRET}},
     "payload.code", "has more than 0 properties"),
    ("minProperties", obj({"type": "object", "minProperties": 3}), {"code": {"a": SECRET}},
     "payload.code", "has fewer than 3 properties"),
    ("nested array path", obj({"type": "array", "items": {"type": "integer"}}),
     {"code": [1, SECRET]}, "payload.code[1]", "expected type integer"),
]


def _texts(exc: BaseException):
    """Everything an exception exposes as text, through its whole chain."""
    seen = []
    current = exc
    while current is not None and current not in seen:
        seen.append(current)
        yield str(current)
        yield repr(current)
        yield repr(current.args)
        yield repr(getattr(current, "__dict__", {}))
        current = current.__cause__ or current.__context__
    yield "".join(traceback.format_exception(exc))


def _assert_secret_free(exc, records=()):
    for text in _texts(exc):
        assert SECRET not in text, text
    for record in records:
        rendered = logging.Formatter().format(record)
        assert SECRET not in rendered, rendered


@pytest.mark.parametrize("rule, schema, payload, path, words", CASES, ids=[c[0] for c in CASES])
def test_a_violation_names_the_path_and_rule_without_the_value(rule, schema, payload, path, words):
    with pytest.raises(SchemaValidationError) as info:
        _validate("otp.verify", payload, schema)
    exc = info.value
    _assert_secret_free(exc)
    assert exc.__cause__ is None and exc.__context__ is None
    assert str(exc) == f"payload for 'otp.verify' violates schema: {path}: {words}"
    assert (exc.path, exc.rule) == (path, words)


def test_format_rules_are_described_without_the_value():
    from stapel_core.comm.schema_errors import describe_schema_error

    checker = jsonschema.Draft202012Validator.FORMAT_CHECKER
    validator = jsonschema.Draft202012Validator(
        obj({"type": "string", "format": "email"}), format_checker=checker
    )
    error = next(validator.iter_errors({"code": SECRET}))
    path, rule = describe_schema_error(error, schema=obj({"type": "string"}))
    assert (path, rule) == ("payload.code", "is not a valid email")


def test_an_unknown_rule_is_named_not_quoted():
    from stapel_core.comm.schema_errors import describe_schema_error

    error = jsonschema.ValidationError(
        f"{SECRET} broke a rule", validator="x-custom", path=["code"], instance=SECRET,
    )
    path, rule = describe_schema_error(error)
    assert SECRET not in path + rule
    assert rule == "violates the 'x-custom' rule"


def test_an_error_shape_the_describer_cannot_read_still_names_the_rule():
    from stapel_core.comm.schema_errors import describe_schema_error

    class Unreadable:
        def __iter__(self):
            raise TypeError(SECRET)

    error = jsonschema.ValidationError(
        "x", validator="type", validator_value=Unreadable(), path=["code"], instance=SECRET,
    )
    assert describe_schema_error(error, schema=obj({})) == ("payload.code", "violates the 'type' rule")


def test_the_caller_side_call_carries_no_value(caplog):
    register_function("otp.verify_call", lambda p: p, schema=CASES[0][1])
    try:
        with override_settings(STAPEL_COMM={"VALIDATE_SCHEMAS": True}):
            with pytest.raises(SchemaValidationError) as info:
                call("otp.verify_call", {"code": NUM})
    finally:
        function_registry._providers.pop("otp.verify_call", None)
        function_registry._schemas.pop("otp.verify_call", None)
    _assert_secret_free(info.value, caplog.records)


def test_the_http_server_side_logs_and_answers_no_value(caplog):
    from stapel_core.comm.http import FunctionCallView

    register_function("otp.verify_http", lambda p: p, schema=CASES[0][1])
    caplog.set_level(logging.DEBUG)
    try:
        with override_settings(STAPEL_COMM={"VALIDATE_SCHEMAS": True}):
            request = APIRequestFactory().post(
                "/api/_functions/otp.verify_http/", {"payload": {"code": NUM}}, format="json"
            )
            response = FunctionCallView.as_view(permission_classes=[])(
                request, name="otp.verify_http"
            )
    finally:
        function_registry._providers.pop("otp.verify_http", None)
        function_registry._schemas.pop("otp.verify_http", None)
    assert response.status_code == 500
    assert "payload.code" in response.data["error"]
    assert SECRET not in repr(response.data)
    assert caplog.records, "the server logs the refusal"
    for record in caplog.records:
        assert SECRET not in logging.Formatter().format(record)


def test_a_consumer_schema_refusal_is_parked_without_the_value(caplog):
    from stapel_core.bus import Event
    from stapel_core.comm import actions
    from stapel_core.comm.registry import action_registry

    seen = []

    def handler(event):
        seen.append(event)

    action_registry.subscribe("otp.sent", handler, schema=CASES[0][1])
    caplog.set_level(logging.DEBUG)
    try:
        event = Event(event_type="otp.sent", service="t", payload={"code": NUM})
        actions.deliver_to_subscribers(event, [handler])
    finally:
        action_registry._subscribers.pop("otp.sent", None)
        action_registry._consumer_schemas.pop("otp.sent", None)
    assert seen == []
    assert any("payload.code" in r.getMessage() for r in caplog.records)
    for record in caplog.records:
        assert SECRET not in logging.Formatter().format(record)


def test_gateway_args_refusal_carries_no_value(caplog):
    from stapel_core import gateway
    from stapel_core.gateway import ArgsInvalid, CallerContext, VerbPolicy, register_verb, verb_registry

    verb_registry.clear()
    register_verb(
        "otp.check", handler=lambda args, caller: args,
        schema={"type": "object", "properties": {"code": {"type": "string", "maxLength": 2}}},
        policy=VerbPolicy(),
    )
    caplog.set_level(logging.DEBUG)
    try:
        with pytest.raises(ArgsInvalid) as info:
            gateway.invoke(
                "otp.check", {"code": SECRET},
                caller=CallerContext(channel="internal", project="p1", container="c1"),
            )
    finally:
        verb_registry.clear()
    assert "args.code" in str(info.value)
    _assert_secret_free(info.value)
    for record in caplog.records:
        if record.name.startswith("stapel_core.gateway.audit"):
            continue  # the audit trail records the arguments by design
        assert SECRET not in logging.Formatter().format(record)


# ---------------------------------------------------------------------------
# Property names the caller chose are data too
# ---------------------------------------------------------------------------

KEY = "tok_live_KEYNAME_99x"

#: (case, schema, payload, expected path, expected rule text); KEY is a NAME.
NAME_CASES = [
    ("additionalProperties false", {"type": "object", "properties": {}, "additionalProperties": False},
     {KEY: 1}, "payload", "1 unexpected property"),
    ("patternProperties miss", {"type": "object", "patternProperties": {"^x_": {}},
                                "additionalProperties": False},
     {KEY: 1, "x_ok": 1, "other": 2}, "payload", "2 unexpected properties"),
    ("value schema under additionalProperties", {"type": "object", "additionalProperties": {"type": "integer"}},
     {KEY: "x"}, "payload.<key>", "expected type integer"),
    ("nested value schema", obj({"type": "object", "additionalProperties": {
        "type": "object", "properties": {"code": {"type": "integer"}}}}),
     {"code": {KEY: {"code": "x"}}}, "payload.code.<key>.code", "expected type integer"),
    ("propertyNames", {"type": "object", "propertyNames": {"pattern": "^[a-z]+$"}},
     {KEY: 1}, "payload", "has a property name the schema does not allow"),
    ("unevaluatedProperties", {"type": "object", "properties": {"a": {}}, "unevaluatedProperties": False},
     {"a": 1, KEY: 1}, "payload", "has properties the schema does not evaluate"),
    ("name declared only by dependentRequired", {"type": "object",
     "dependentRequired": {"code": ["phone"]}, "additionalProperties": {"type": "integer"}},
     {"code": "x", "phone": 1}, "payload.code", "expected type integer"),
    ("name declared only as a dependency", {"type": "object",
     "dependentRequired": {"code": ["phone"]}, "additionalProperties": {"type": "integer"}},
     {"code": 1, "phone": "x"}, "payload.phone", "expected type integer"),
    ("declared name equal to a caller key elsewhere", {"type": "object", "properties": {
        "m": {"type": "object", "additionalProperties": {"type": "integer"}}}},
     {"m": {"m": "x"}}, "payload.m.m", "expected type integer"),
]


@pytest.mark.parametrize("case, schema, payload, path, words", NAME_CASES, ids=[c[0] for c in NAME_CASES])
def test_a_caller_chosen_property_name_is_never_written(case, schema, payload, path, words, caplog):
    with pytest.raises(SchemaValidationError) as info:
        _validate("otp.verify", payload, schema)
    exc = info.value
    for text in _texts(exc):
        assert KEY not in text, text
    assert (exc.path, exc.rule) == (path, words)


def test_a_caller_chosen_name_stays_out_of_the_server_reply_and_logs(caplog):
    from stapel_core.comm.http import FunctionCallView

    schema = {"type": "object", "additionalProperties": {"type": "integer"}}
    register_function("otp.by_key", lambda p: p, schema=schema)
    caplog.set_level(logging.DEBUG)
    try:
        with override_settings(STAPEL_COMM={"VALIDATE_SCHEMAS": True}):
            request = APIRequestFactory().post(
                "/api/_functions/otp.by_key/", {"payload": {KEY: SECRET}}, format="json"
            )
            response = FunctionCallView.as_view(permission_classes=[])(request, name="otp.by_key")
    finally:
        function_registry._providers.pop("otp.by_key", None)
        function_registry._schemas.pop("otp.by_key", None)
    assert response.status_code == 500
    assert KEY not in repr(response.data) and SECRET not in repr(response.data)
    for record in caplog.records:
        rendered = logging.Formatter().format(record)
        assert KEY not in rendered and SECRET not in rendered


def test_without_the_schema_every_key_is_a_placeholder():
    from stapel_core.comm.schema_errors import describe_schema_error

    error = jsonschema.ValidationError(
        "x", validator="type", validator_value="integer", path=["code", 3, KEY], instance=SECRET,
    )
    assert describe_schema_error(error) == ("payload.<key>[3].<key>", "expected type integer")


# ---------------------------------------------------------------------------
# Length: a few hundred characters whatever the payload or schema
# ---------------------------------------------------------------------------

CAP = 400


@pytest.mark.parametrize("payload, schema", [
    ({"k" * 200_000: "x"}, {"type": "object", "additionalProperties": {"type": "integer"}}),
    ({"k" * 200_000: 1}, {"type": "object", "additionalProperties": False}),
    ({}, {"type": "object", "required": ["p" * 200_000]}),
    ({}, {"type": "object", "required": [f"p{i}" for i in range(500)]}),
    ({"code": "x"}, obj({"type": "string", "pattern": "^" + "a" * 100_000 + "$"})),
    ({"n" * 100_000: "x"}, {"type": "object", "properties": {"n" * 100_000: {"type": "integer"}}}),
])
def test_the_message_is_capped(payload, schema):
    with pytest.raises(SchemaValidationError) as info:
        _validate("otp.verify", payload, schema)
    assert len(str(info.value)) < CAP, len(str(info.value))


def test_a_long_format_or_keyword_name_is_replaced_whole():
    from stapel_core.comm.schema_errors import describe_schema_error

    long_format = jsonschema.ValidationError(
        "x", validator="format", validator_value="f" * 100_000, path=["code"], instance=SECRET,
    )
    long_keyword = jsonschema.ValidationError(
        "x", validator="x" * 100_000, validator_value=1, path=["code"], instance=SECRET,
    )
    schema = obj({})
    assert describe_schema_error(long_format, schema=schema) == (
        "payload.code", "is not in the schema's format")
    assert describe_schema_error(long_keyword, schema=schema) == (
        "payload.code", "violates the schema's rule")


def test_a_deep_path_is_elided_at_segment_boundaries():
    schema = {"type": "object", "properties": {"a": {"type": "array", "items": {
        "type": "array", "items": {"type": "array", "items": {"type": "array", "items": {
            "type": "array", "items": {"type": "array", "items": {"type": "array", "items": {
                "type": "integer"}}}}}}}}}}
    payload = {"a": [[[[[[[SECRET]]]]]]]}
    with pytest.raises(SchemaValidationError) as info:
        _validate("otp.verify", payload, schema)
    assert info.value.path == "payload.a[0].…[0][0][0][0]"


def test_many_missing_required_names_are_counted_past_five():
    required = [f"p{i}" for i in range(8)]
    with pytest.raises(SchemaValidationError) as info:
        _validate("otp.verify", {}, {"type": "object", "required": required})
    assert info.value.rule == "missing required properties 'p0', 'p1', 'p2', 'p3', 'p4' and 3 more"
