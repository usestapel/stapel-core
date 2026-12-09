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
     {"code": SECRET}, "payload", "unexpected property 'code'"),
    ("additionalProperties with patterns",
     {"type": "object", "properties": {"id": {}}, "patternProperties": {"^x-": {}},
      "additionalProperties": False},
     {"id": 1, "x-trace": SECRET, "code": SECRET, "phone": SECRET}, "payload",
     "unexpected properties 'code', 'phone'"),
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
     "payload", "is not allowed here (false schema)"),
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
    path, rule = describe_schema_error(error)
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
    assert describe_schema_error(error) == ("payload.code", "violates the 'type' rule")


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
