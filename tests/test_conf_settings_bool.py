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
def test_no_answer_is_the_default(settings, raw):
    settings.STAPEL_TESTBOOL = {"USE_MOCK_SMS_OTP": raw, "REQUIRE_SIGNATURE": raw}
    conf = _auth_like()
    assert conf.USE_MOCK_SMS_OTP is False
    assert conf.REQUIRE_SIGNATURE is True
    assert check_settings_bools() == []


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
    assert conf.bool_rejected("USE_MOCK_SMS_OTP") is True


def test_e005_sees_a_flat_setting(settings):
    settings.USE_MOCK_SMS_OTP = "nope"
    _conf = _auth_like()
    [finding] = [f for f in check_settings_bools() if "STAPEL_TESTBOOL" in f.msg]
    assert "USE_MOCK_SMS_OTP" in finding.msg


@pytest.mark.parametrize("raw", [True, False, None, 0, 1, "false", "on", ""])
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


@pytest.mark.parametrize("raw,expected", [(True, True), (False, False), (None, False)])
def test_literal_bool_takes_real_bools(settings, raw, expected):
    settings.STAPEL_TESTHATCH = {"ACCEPT": raw}
    assert _hatch().ACCEPT is expected


def test_literal_bools_need_a_bool_default():
    with pytest.raises(ValueError, match="literal_bools"):
        AppSettings("STAPEL_TESTHATCH", defaults={"ACCEPT": None}, literal_bools=("ACCEPT",))
