"""The token sync and the refusal memory, at their edges.

* The username validator refuses the reserved shape in the NFKC form the
  user model stores, not only in the raw text (fullwidth and mathematical
  letters normalise onto it).
* A demotion lands when the identity columns cannot be written: an email
  another row holds AND a phone colliding on an index the seam cannot
  attribute, or a value too long for its column (then the token is still
  refused, as before).
* A phone claim is compared in the stored (E.164) form: an unchanged number
  sent un-normalised is not rewritten on every request.
* A host user model exposing a claim as a property (not a column) does not
  make the sync refuse the token.
* The refusal memory key is per service; an entry this module did not write
  is a miss; a refusal window that is not a finite number of seconds is
  invalid and gives the default.
"""
import uuid

import pytest
from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection, models
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from stapel_core.django.jwt.utils import (
    _sync_user_from_jwt,
    get_or_create_user_from_jwt,
    resolve_jwt_user,
)
from stapel_core.django.users import shadow
from stapel_core.django.users.validators import StapelUsernameValidator

User = get_user_model()

requires_postgres = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs a real Postgres: set STAPEL_TEST_DATABASE_URL (MODULE.md)",
)


@pytest.fixture
def consumer():
    with override_settings(JWT_CREATE_USERS_FROM_TOKEN=True):
        yield


def _claims(uid, **extra):
    claims = {"user_id": str(uid), "username": f"n_{uuid.UUID(str(uid)).hex[:8]}",
              "is_active": True, "is_staff": False, "is_superuser": False}
    claims.update(extra)
    return claims


def _admin(**extra):
    return User.objects.create_user(pk=uuid.uuid4(), username=f"a_{uuid.uuid4().hex[:8]}",
                                    is_staff=True, is_superuser=True,
                                    staff_roles=["support"], **extra)


def _flags(pk):
    return User.objects.filter(pk=pk).values_list("is_staff", "is_superuser",
                                                  "staff_roles").get()


def _updates(ctx):
    return [q["sql"] for q in ctx.captured_queries
            if q["sql"].lstrip().upper().startswith("UPDATE") and '"users"' in q["sql"]]


def _index(sql):
    with connection.cursor() as cursor:
        cursor.execute(sql)


RESERVED = shadow.shadow_reserved_username(uuid.UUID(int=5))


class TestTheValidatorSeesTheStoredForm:
    """F4."""

    @pytest.mark.parametrize("raw", [
        "ｓ" + RESERVED[1:],  # fullwidth s
        RESERVED[:7] + "".join(chr(0xFF10 + int(c)) if c.isdigit() else c
                               for c in RESERVED[7:]),  # fullwidth digits
        "\U0001d42c" + RESERVED[1:],  # mathematical bold s
        RESERVED.upper(),
    ], ids=["fullwidth-s", "fullwidth-hex", "math-bold-s", "upper"])
    def test_a_form_normalising_onto_the_reserved_shape_is_refused(self, raw):
        with pytest.raises(ValidationError):
            StapelUsernameValidator()(raw)

    @pytest.mark.parametrize("name", ["alice", "acme/alice", "ｊｏｈｎ",
                                      "shadow_short", RESERVED + "0"])
    def test_ordinary_names_are_unchanged(self, name):
        StapelUsernameValidator()(name)

    @pytest.mark.parametrize("name", ["a／b", "a//b", "/a", "a b"])
    def test_what_was_refused_still_is(self, name):
        with pytest.raises(ValidationError):
            StapelUsernameValidator()(name)


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestADemotionLands:
    """F9 and F10."""

    def test_an_attributed_email_and_an_unattributed_phone(self):
        _index('CREATE UNIQUE INDEX sync_h_email ON "users" (email)')
        _index('CREATE UNIQUE INDEX sync_h_phone ON "users" (substr(phone, 1, 11))')
        User.objects.create_user(pk=uuid.uuid4(), username="holder",
                                 email="taken@example.com", phone="+79990000001")
        admin = _admin(email="mine@example.com")

        user, reason = resolve_jwt_user(_claims(
            admin.pk, email="taken@example.com", phone="+79990000002", staff_roles=[]))

        assert reason is None and user is not None
        assert _flags(admin.pk) == (False, False, [])
        stored = User.objects.filter(pk=admin.pk).values_list("email", "phone").get()
        assert stored == ("mine@example.com", None)

    @requires_postgres
    @pytest.mark.parametrize("claim", [
        {"phone": "+7999" + "1" * 30},
        {"email": "x" * 300 + "@example.com"},
    ], ids=["phone", "email"])
    def test_a_value_too_long_for_its_column(self, claim):
        admin = _admin(email="mine@example.com")

        user, reason = resolve_jwt_user(_claims(admin.pk, staff_roles=[], **claim))

        assert user is None and reason  # refused, as before
        assert _flags(admin.pk) == (False, False, [])
        assert User.objects.filter(pk=admin.pk).values_list("email", flat=True).get() \
            == "mine@example.com"


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
def test_an_unchanged_phone_sent_unnormalised_is_not_rewritten():
    """F10."""
    uid = uuid.uuid4()
    get_or_create_user_from_jwt(_claims(uid, phone="+7 999 123-45-67"))
    assert User.objects.get(pk=uid).phone == "+79991234567"
    with CaptureQueriesContext(connection) as ctx:
        get_or_create_user_from_jwt(_claims(uid, phone="+7 999 123-45-67"))
    assert _updates(ctx) == []
    with CaptureQueriesContext(connection) as ctx:
        get_or_create_user_from_jwt(_claims(uid, phone="+7 999 123-45-68"))
    assert len(_updates(ctx)) == 1
    assert User.objects.get(pk=uid).phone == "+79991234568"


def _define_host_user():
    class SyncHostUser(models.Model):
        id = models.UUIDField(primary_key=True)
        email = models.EmailField(null=True)
        is_staff = models.BooleanField(default=False)
        is_superuser = models.BooleanField(default=False)
        extra = models.JSONField(default=dict)

        class Meta:
            app_label = "users"

        @property
        def staff_roles(self):
            return self.extra.get("roles", [])

        @staff_roles.setter
        def staff_roles(self, value):
            self.extra = {**self.extra, "roles": list(value)}

    return SyncHostUser


@pytest.fixture(scope="module")
def host_user(django_db_setup, django_db_blocker):
    model = _define_host_user()
    with django_db_blocker.unblock():
        with connection.schema_editor() as editor:
            editor.create_model(model)
    try:
        yield model
    finally:
        with django_db_blocker.unblock():
            with connection.schema_editor() as editor:
                editor.delete_model(model)
        apps.all_models["users"].pop(model._meta.model_name, None)
        apps.clear_cache()


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
def test_a_claim_the_host_model_keeps_as_a_property(host_user):
    """F11: ``staff_roles`` is a property here, not a column."""
    row = host_user.objects.create(id=uuid.uuid4(), email="old@example.com")

    synced = _sync_user_from_jwt(row, _claims(row.pk, is_staff=True, is_superuser=True,
                                              staff_roles=["support"],
                                              email="new@example.com"))

    assert synced is row
    stored = host_user.objects.filter(pk=row.pk).values_list(
        "is_staff", "is_superuser", "email").get()
    assert stored == (True, True, "new@example.com")


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
class TestTheRefusalMemory:
    """F12."""

    def test_the_key_is_per_service(self):
        with override_settings(STAPEL_SERVICE_NAME="svc-a"):
            key_a = shadow._refusal_key("token", "x")
        with override_settings(STAPEL_SERVICE_NAME="svc-b"):
            key_b = shadow._refusal_key("token", "x")
        with override_settings(STAPEL_SERVICE_NAME="", SERVICE_NAME="svc-c"):
            key_c = shadow._refusal_key("token", "x")
        assert len({key_a, key_b, key_c}) == 3
        assert "svc-a" in key_a and "svc-c" in key_c

    def test_without_a_service_name_it_does_not_depend_on_the_key_prefix(self):
        from django.conf import settings

        with override_settings(STAPEL_SERVICE_NAME="", SERVICE_NAME=""):
            key = shadow._refusal_key("token", "x")
            caches = {"default": {**settings.CACHES["default"], "KEY_PREFIX": "other"}}
            with override_settings(CACHES=caches):
                assert shadow._refusal_key("token", "x") == key
        assert key.startswith("stapel:shadow_refused:db-")

    def test_another_services_refusal_does_not_refuse_here(self):
        holder = User.objects.create_user(pk=uuid.uuid4(), username="o1",
                                          email="same@example.com")
        uid = uuid.uuid4()
        with override_settings(STAPEL_SERVICE_NAME="peer"):
            shadow.remember_shadow_refusal("token", uid, {"email": str(holder.pk)})
        user, reason = resolve_jwt_user(_claims(uid, email="same@example.com"))
        assert reason is None and str(user.pk) == str(uid)

    @pytest.mark.parametrize("entry", [1, "refused", ["x"], True])
    def test_an_entry_this_module_did_not_write_is_a_miss(self, entry):
        uid = uuid.uuid4()
        cache.set(shadow._refusal_key("token", uid), entry, 60)
        user, reason = resolve_jwt_user(_claims(uid))
        assert reason is None and str(user.pk) == str(uid)

    @pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan"), 10 ** 400,
                                       1e300, "inf", "abc", None, []])
    def test_an_invalid_window_gives_the_default(self, value):
        with override_settings(STAPEL_JWT_SHADOW_REFUSAL_TTL=value):
            assert shadow.shadow_refusal_ttl() == shadow.SHADOW_REFUSAL_TTL

    @pytest.mark.parametrize("value,expected", [(0, 0), (-5, -5), ("30", 30), (2.9, 2)])
    def test_valid_windows_are_unchanged(self, value, expected):
        with override_settings(STAPEL_JWT_SHADOW_REFUSAL_TTL=value):
            assert shadow.shadow_refusal_ttl() == expected

