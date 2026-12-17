"""A bool setting written as a string in the settings module reads as a bool.

``AppSettings`` parsed a bool-declared key from the ENVIRONMENT, but handed a
value from the ``STAPEL_<MOD>`` dict or a flat setting back untouched. A host
that forwards an env var there (``"USE_MOCK_SMS_OTP": os.environ.get(...)``)
passed ``"false"``, which is truthy: the mock OTP switch turned ON. The dict,
the flat setting and the environment now share one rule
(:func:`stapel_core.conf.strict_bool`); a value that is no boolean answer runs
the declared default and is ``stapel_core.conf.E005``.
"""
import pytest

from stapel_core.conf import AppSettings, strict_bool
from stapel_core.conf_checks import E005_BOOL_SETTING, check_settings_bools

FALSE_WORDS = ["false", "False", "FALSE", "0", "off", "no", " no ", 0]
TRUE_WORDS = ["true", "True", "1", "on", "yes", 1]
UNRECOGNISED = ["nope", "enabled", 2, 0.0, ["x"], {"a": 1}]


def _auth_like(**kwargs):
    # The shape of a library's mock-OTP switches: off by default, a string
    # from the environment forwarded by the host's settings module.
    return AppSettings(
        "STAPEL_TESTBOOL",
        defaults={"USE_MOCK_SMS_OTP": False, "REQUIRE_SIGNATURE": True, "LABEL": "x"},
        **kwargs,
    )


@pytest.mark.parametrize("raw", FALSE_WORDS)
def test_false_word_in_the_dict_is_false(settings, raw):
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": raw, "REQUIRE_SIGNATURE": raw}
    conf = _auth_like()
    assert conf.USE_MOCK_SMS_OTP is False
    assert conf.REQUIRE_SIGNATURE is False


@pytest.mark.parametrize("raw", FALSE_WORDS)
def test_false_word_in_a_flat_setting_is_false(settings, raw):
    settings.USE_MOCK_SMS_OTP = raw
    conf = _auth_like()
    assert conf.USE_MOCK_SMS_OTP is False


@pytest.mark.parametrize("raw", TRUE_WORDS)
def test_true_word_is_true(settings, raw):
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": raw}
    assert _auth_like().USE_MOCK_SMS_OTP is True


@pytest.mark.parametrize("raw", FALSE_WORDS)
def test_mock_switch_with_a_no_env_declaration(settings, raw):
    # The sibling shape: bool keys are no_env, the host forwards env itself.
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": raw}
    conf = _auth_like(no_env=("USE_MOCK_SMS_OTP",))
    assert bool(getattr(conf, "USE_MOCK_SMS_OTP")) is False


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_none_and_blank_written_in_settings_are_false(settings, raw):
    # As in 0.105.2 (bool() of them): a default-on key given "" or None by a
    # host forwarding os.environ.get("X", "") must not flip on.
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": raw, "REQUIRE_SIGNATURE": raw}
    conf = _auth_like()
    assert conf.USE_MOCK_SMS_OTP is False
    assert conf.REQUIRE_SIGNATURE is False
    assert [f for f in check_settings_bools() if "STAPEL_TESTBOOL" in f.msg] == []


@pytest.mark.parametrize("raw", ["", "   "])
def test_blank_in_the_environment_is_unset(monkeypatch, raw):
    monkeypatch.setenv("REQUIRE_SIGNATURE", raw)
    assert _auth_like().REQUIRE_SIGNATURE is True


@pytest.mark.parametrize("raw", UNRECOGNISED)
def test_unrecognised_value_runs_the_default(settings, raw):
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": raw, "REQUIRE_SIGNATURE": raw}
    conf = _auth_like()
    assert conf.USE_MOCK_SMS_OTP is False
    assert conf.REQUIRE_SIGNATURE is True


@pytest.mark.parametrize("raw", UNRECOGNISED)
def test_e005_names_namespace_key_and_type(settings, raw):
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": raw}
    conf = _auth_like()
    findings = [f for f in check_settings_bools() if "STAPEL_TESTBOOL" in f.msg]
    assert [f.id for f in findings] == [E005_BOOL_SETTING]
    assert "STAPEL_TESTBOOL.USE_MOCK_SMS_OTP" in findings[0].msg
    assert type(raw).__name__ in findings[0].msg
    assert "runs its declared default (False)" in findings[0].msg
    assert "surface" not in findings[0].msg
    assert "1/true/yes/on" in findings[0].hint
    assert conf.bool_rejected("USE_MOCK_SMS_OTP") is True


def test_e005_does_not_print_a_long_value(settings):
    dsn = "postgres://admin:hunter2@db.internal:5432/main"
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": dsn}
    _auth_like()
    [finding] = [f for f in check_settings_bools() if "STAPEL_TESTBOOL" in f.msg]
    assert "hunter2" not in finding.msg and "postgres" not in finding.msg
    assert "a str" in finding.msg


def test_e005_shows_a_short_word(settings):
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": "nope"}
    _auth_like()
    [finding] = [f for f in check_settings_bools() if "STAPEL_TESTBOOL" in f.msg]
    assert "'nope'" in finding.msg


LEAKS = [
    "sk_live_AbC123xy", "ghp_shorttoken12", 1234567890123456,
    "redis://cache.internal:6379/0",
]


@pytest.mark.parametrize("raw", LEAKS)
def test_e005_and_log_never_print_a_token(settings, caplog, raw):
    from stapel_core import conf as conf_module

    conf_module._LOGGED_REJECTIONS.discard(("STAPEL_TESTBOOL", "USE_MOCK_SMS_OTP"))
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": raw}
    conf = _auth_like()
    with caplog.at_level("ERROR", logger="stapel_core.conf"):
        assert conf.USE_MOCK_SMS_OTP is False
    [finding] = [f for f in check_settings_bools() if "STAPEL_TESTBOOL" in f.msg]
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "USE_MOCK_SMS_OTP" in logged
    for text in (finding.msg, logged):
        assert str(raw) not in text
        assert str(raw)[:6] not in text
    assert type(raw).__name__ in finding.msg


@pytest.mark.parametrize("raw,shown", [
    ("nope", "'nope'"), ("enabled", "'enabled'"), ("maybe", "'maybe'"),
    (2, "(2)"), (1000, "(1000)"), (-1000, "(-1000)"),
])
def test_describe_value_shows_small_things(raw, shown):
    from stapel_core.conf import describe_value

    assert shown in describe_value(raw)


@pytest.mark.parametrize("raw", ["abcdefghi", "abc123", "a_b", "ab-cd", 1001, -1001, 1.5])
def test_describe_value_hides_the_rest(raw):
    from stapel_core.conf import describe_value

    assert str(raw) not in describe_value(raw)


def test_describe_value_prints_size_not_content():
    from stapel_core.conf import describe_value

    assert describe_value("sk_live_AbC123xy") == "a str (16 chars)"
    assert describe_value(True) == "True"
    assert describe_value(None) == "None"


def test_log_line_asserts_no_fallback_value(settings, caplog):
    from stapel_core import conf as conf_module

    conf_module._LOGGED_REJECTIONS.discard(("STAPEL_TESTBOOL", "REQUIRE_SIGNATURE"))
    settings.STAPEL_TESTBOOL = {"REQUIRE_SIGNATURE": "nope"}
    conf = _auth_like()
    with caplog.at_level("ERROR", logger="stapel_core.conf"):
        conf.REQUIRE_SIGNATURE
    [line] = [r.getMessage() for r in caplog.records if "REQUIRE_SIGNATURE" in r.getMessage()]
    assert "reads as" not in line
    assert "stapel_core.conf.E005" in line


def test_rejection_is_logged_once(settings, caplog):
    from stapel_core import conf as conf_module

    conf_module._LOGGED_REJECTIONS.discard(("STAPEL_TESTBOOL", "REQUIRE_SIGNATURE"))
    settings.STAPEL_TESTBOOL = {"REQUIRE_SIGNATURE": "nope"}
    conf = _auth_like()
    with caplog.at_level("ERROR", logger="stapel_core.conf"):
        assert conf.REQUIRE_SIGNATURE is True
        conf.reload()
        assert conf.REQUIRE_SIGNATURE is True
    lines = [r for r in caplog.records if "STAPEL_TESTBOOL.REQUIRE_SIGNATURE" in r.getMessage()]
    assert len(lines) == 1
    assert lines[0].levelname == "ERROR"


class _TwoNames(AppSettings):
    def env_var_names(self, key):
        return ("P_A", "P_B")


def test_bool_rejected_agrees_with_the_value_read(monkeypatch):
    # The first name is blank (skipped), the second is not a word: the value
    # read is the default, and the rejection is the one recorded then.
    monkeypatch.setenv("P_A", "")
    monkeypatch.setenv("P_B", "nope")
    conf = _TwoNames("STAPEL_TESTTWO", defaults={"GATE": True})
    assert conf.GATE is True
    assert conf.bool_rejected("GATE") is True


def test_reload_clears_the_rejection(settings):
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": "nope"}
    conf = _auth_like()
    assert conf.bool_rejected("USE_MOCK_SMS_OTP") is True
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": "false"}
    assert conf.bool_rejected("USE_MOCK_SMS_OTP") is False


@pytest.mark.parametrize("raw", UNRECOGNISED)
def test_fail_closed_key_reads_false_on_a_rejected_value(settings, raw):
    settings.STAPEL_TESTFC = {"REQUIRE_SIGNATURE": raw}
    conf = AppSettings(
        "STAPEL_TESTFC", defaults={"REQUIRE_SIGNATURE": True},
        fail_closed=("REQUIRE_SIGNATURE",),
    )
    assert conf.REQUIRE_SIGNATURE is False
    [finding] = [f for f in check_settings_bools() if "STAPEL_TESTFC" in f.msg]
    assert "a URL surface it gates stays closed" in finding.msg


def test_e005_sees_a_flat_setting(settings):
    settings.USE_MOCK_SMS_OTP = "nope"
    _conf = _auth_like()
    [finding] = [f for f in check_settings_bools() if "STAPEL_TESTBOOL" in f.msg]
    assert "USE_MOCK_SMS_OTP" in finding.msg


@pytest.mark.parametrize("raw", [True, False, None, 0, 1, "false", "on", "", "  "])
def test_e005_is_silent_on_answers(settings, raw):
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": raw}
    conf = _auth_like()
    assert [f for f in check_settings_bools() if "STAPEL_TESTBOOL" in f.msg] == []
    assert conf.bool_rejected("USE_MOCK_SMS_OTP") is False


def test_non_bool_keys_are_untouched(settings):
    settings.STAPEL_TESTBOOL = {"LABEL": "false"}
    conf = _auth_like()
    assert conf.LABEL == "false"
    assert conf.bool_rejected("LABEL") is False


@pytest.mark.parametrize("value,expected", [
    (True, True), (False, False), (1, True), (0, False), ("Yes", True), ("off", False),
    (None, False), ("", False), ("  ", False),
])
def test_strict_bool(value, expected):
    assert strict_bool(value) is expected


@pytest.mark.parametrize("value", ["nope", 2, 0.0, [], object()])
def test_strict_bool_refuses(value):
    with pytest.raises(ValueError):
        strict_bool(value)


# literal_bools: a trust hatch opens only on a real True.

def _hatch():
    return AppSettings(
        "STAPEL_TESTHATCH", defaults={"ACCEPT": False}, literal_bools=("ACCEPT",),
    )


@pytest.mark.parametrize("raw", ["true", "1", "on", 1])
def test_literal_bool_refuses_words(settings, raw):
    settings.STAPEL_TESTHATCH = {"ACCEPT": raw}
    conf = _hatch()
    assert conf.ACCEPT is False
    assert conf.bool_rejected("ACCEPT") is True
    [finding] = [f for f in check_settings_bools() if "STAPEL_TESTHATCH" in f.msg]
    assert finding.id == E005_BOOL_SETTING
    assert "only a real True or False" in finding.hint
    assert "1/true/yes/on" not in finding.hint


@pytest.mark.parametrize("raw,expected", [(True, True), (False, False), (None, False), ("", None)])
def test_literal_bool_takes_real_bools(settings, raw, expected):
    settings.STAPEL_TESTHATCH = {"ACCEPT": raw}
    conf = _hatch()
    if expected is None:  # a blank string is a word, not a literal: rejected
        assert conf.ACCEPT is False and conf.bool_rejected("ACCEPT") is True
    else:
        assert conf.ACCEPT is expected


def test_literal_bools_need_a_bool_default():
    with pytest.raises(ValueError, match="literal_bools"):
        AppSettings("STAPEL_TESTHATCH", defaults={"ACCEPT": None}, literal_bools=("ACCEPT",))
