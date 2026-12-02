"""The username pattern exported to OpenAPI compiles in ECMAScript.

drf-spectacular emits ``StapelUsernameValidator.regex`` with ``\\Z``/``\\A``
rewritten to ``$``/``^``; frontend codegen compiles it as a JavaScript regex
without flags. Only constructs valid in both Python ``re`` and ECMAScript may
appear, and the emitted pattern must accept and refuse the same ASCII names
as the Python validator.
"""
import json
import re
import shutil
import subprocess
import uuid

import pytest
from django.core.exceptions import ValidationError

from stapel_core.django.users.validators import StapelUsernameValidator


def _emitted() -> str:
    # The exact transformation drf_spectacular.openapi applies to RegexValidator.
    pattern = StapelUsernameValidator.regex
    pattern = pattern.encode("ascii", "backslashreplace").decode()
    return pattern.replace(r"\Z", "$").replace(r"\A", "^")


EMITTED = r"^(?![sS][hH][aA][dD][oO][wW]_[0-9a-fA-F]{32}$)[\w.@+-]+(?:/[\w.@+-]+)?$"

HEX = uuid.UUID("0123456789abcdef0123456789abcdef").hex
CASES = {
    "alice": True,
    "acme/alice": True,
    "user.name+tag@x-y": True,
    f"shadow_{HEX}": False,
    f"SHADOW_{HEX.upper()}": False,
    f"Shadow_{HEX[:16]}{HEX[16:].upper()}": False,
    f"shadow_{HEX}x": True,
    f"shadow_{HEX[:31]}": True,
    f"xshadow_{HEX}": True,
    f"acme/shadow_{HEX}": True,
    "/alice": False,
    "alice/": False,
    "a/b/c": False,
    "": False,
    "has space": False,
}


def _python_accepts(value: str) -> bool:
    try:
        StapelUsernameValidator()(value)
    except ValidationError:
        return False
    return True


def test_emitted_pattern_is_pinned():
    assert _emitted() == EMITTED


@pytest.mark.parametrize("construct", [
    "(?i", "(?a", "(?s", "(?m", "(?x", "(?u", "(?L",  # inline/scoped flags
    "(?P<", "(?P=",                                  # Python named groups
    "(?>", "*+", "++", "?+", "}+",                   # atomic / possessive
    r"\Z", r"\A", r"\z",                              # Python-only anchors
])
def test_no_python_only_construct(construct):
    assert construct not in _emitted()


@pytest.mark.parametrize("value, ok", sorted(CASES.items()))
def test_emitted_pattern_agrees_with_the_validator(value, ok):
    assert _python_accepts(value) is ok
    assert bool(re.fullmatch(_emitted(), value)) is ok


def test_node_compiles_it_and_agrees():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not on PATH")
    script = (
        "const re = new RegExp(process.argv[1]);"
        "const cases = JSON.parse(process.argv[2]);"
        "console.log(JSON.stringify(cases.map(c => re.test(c))));"
    )
    values = sorted(CASES)
    out = subprocess.run([node, "-e", script, _emitted(), json.dumps(values)],
                         capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [CASES[v] for v in values]
