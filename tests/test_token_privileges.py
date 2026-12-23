"""A token issued before the issuer lowered a privilege does not bring it back.

Also the list of what a token may write at all: every column the sync writes
is in ``TOKEN_FIELDS``, and every restricted one has a test here.
"""
import ast
import inspect
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist
from django.db import connection, transaction
from django.db.models.signals import post_save
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext, isolate_apps

from stapel_core.access.sources import claim_roles
from stapel_core.core.revocation_store import revocation_cache
from stapel_core.django.jwt import privileges, utils
from stapel_core.django.jwt.privileges import (
    INFORMATIONAL,
    TOKEN_FIELDS,
    publish_privileges,
)
from stapel_core.django.jwt.provider import jwt_provider
from stapel_core.django.jwt.utils import get_or_create_user_from_jwt
from stapel_core.django.users.models import AbstractStapelUser
from tests.test_guest_flag_sync import serving
from tests.test_inactive_identity import store_down

User = get_user_model()
pytestmark = pytest.mark.django_db

STAFF = {"is_staff": True, "is_superuser": True, "staff_roles": ["editor", "support"]}
NOBODY = {"is_staff": False, "is_superuser": False, "staff_roles": []}
T0 = 1_900_000_000


@pytest.fixture(autouse=True)
def service():
    with serving(ROOT_URLCONF="tests.privilege_urls"):
        privileges.connect_privileges_broadcast()
        yield
        post_save.disconnect(
            sender=User, dispatch_uid="stapel_core_user_privileges_broadcast")


def account(**fields):
    uid = uuid.uuid4()
    return User.objects.create_user(
        pk=uid, username=f"n{uid.hex[:12]}", email=f"{uid.hex[:8]}@example.com", **fields)


def claims(user, at, **over):
    data = utils.serialize_user_to_jwt_data(user)
    return {**data, "iat": at, "exp": at + 3600, **over}


@pytest.fixture
def issuer(django_capture_on_commit_callbacks):
    """Save the account at the issuer at a given time."""
    def save(user, at, update_fields=None, **fields):
        for name, value in fields.items():
            setattr(user, name, value)
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False), \
                patch.object(privileges.time, "time", return_value=at), \
                django_capture_on_commit_callbacks(execute=True):
            user.save(update_fields=update_fields)
    return save


def copy_still_holds(user, **fields):
    """The copy of a service no event has reached."""
    User.objects.filter(pk=user.pk).update(**fields)


def held(user):
    return User.objects.filter(pk=user.pk).values(*STAFF).get()


@contextmanager
def store_reads():
    seen = []
    store = type(revocation_cache())
    real = store.get

    def get(self, key, *args, **kwargs):
        seen.append(str(key).split(":")[0])
        return real(self, key, *args, **kwargs)

    with patch.object(store, "get", get):
        yield seen


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------


def _assigned_columns(function):
    """Columns *function* assigns on ``user``, by any spelling it uses."""
    tree = ast.parse(inspect.getsource(function).lstrip())
    found = set()
    for node in ast.walk(tree):
        targets = node.targets if isinstance(node, ast.Assign) else (
            [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else [])
        for target in targets:
            if isinstance(target, ast.Attribute) and getattr(target.value, "id", "") == "user":
                found.add(target.attr)
            if isinstance(target, ast.Subscript) and getattr(target.value, "id", "") == "fields":
                found.add(target.slice.value)
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name == "append" and getattr(node.func.value, "id", "") == "changed":
                found.add(node.args[0].value)
            if name == "setattr" and isinstance(node.args[1], ast.Constant):
                found.add(node.args[1].value)
    return found


class TestTheList:
    def test_it_names_every_column_the_writer_assigns(self):
        written = _assigned_columns(utils._sync_user_from_jwt) | _assigned_columns(
            utils._guest_fields)
        assert written == set(TOKEN_FIELDS)

    def test_the_walk_sees_a_new_column(self):
        def writer(user, user_data, changed, fields):
            user.bio = user_data["bio"]
            changed.append("avatar")
            fields["oauth_id"] = 1
            setattr(user, "first_name", "x")

        source = inspect.cleandoc("\n" + inspect.getsource(writer))
        with patch.object(inspect, "getsource", return_value=source):
            assert _assigned_columns(writer) == {"bio", "avatar", "oauth_id", "first_name"}

    @pytest.mark.parametrize("raising", [True, False])
    def test_a_token_that_claims_every_column_changes_only_these(self, raising):
        """Every concrete column is offered as a claim, in the direction the
        writer accepts and in the other one."""
        before = {"is_anonymous": True, "auth_type": "anonymous", **NOBODY} if raising else {
            "is_anonymous": False, "auth_type": "phone", **STAFF}
        after = {"is_anonymous": False, "auth_type": "phone", **STAFF} if raising else {
            "is_anonymous": True, "auth_type": "anonymous", **NOBODY}
        user = account(**before)
        offered = {}
        for field in User._meta.concrete_fields:
            value = getattr(user, field.name)
            if field.primary_key or field.name == "is_active":
                continue
            offered[field.name] = (not value) if isinstance(value, bool) else "2030-01-01"
        offered |= {**after, "email": "new@example.com", "phone": "+12025550143"}
        old = User.objects.filter(pk=user.pk).values().get()
        get_or_create_user_from_jwt({**offered, "user_id": str(user.pk), "iat": T0, "exp": T0 + 1})
        new = User.objects.filter(pk=user.pk).values().get()
        changed = {name for name in new if new[name] != old[name]} - {"updated_at"}
        expected = set(TOKEN_FIELDS)
        if not raising:
            expected -= {"is_anonymous", "auth_type"}
        assert changed == expected

    @pytest.mark.parametrize("field", sorted(
        name for name, rule in TOKEN_FIELDS.items() if rule != INFORMATIONAL))
    def test_an_older_token_does_not_loosen_a_restricted_field(self, issuer, field):
        if field in STAFF:
            user = account(**STAFF)
            old = claims(user, T0)
            keep = {**STAFF, field: NOBODY[field]}
            issuer(user, T0 + 5, **keep)
            get_or_create_user_from_jwt(old)
            assert held(user) == keep
        else:
            user = account(is_anonymous=True, auth_type="anonymous")
            old = claims(user, T0)
            issuer(user, T0 + 5, is_anonymous=False, auth_type="email")
            get_or_create_user_from_jwt(old)
            assert getattr(User.objects.get(pk=user.pk), field) == {
                "is_anonymous": False, "auth_type": "email"}[field]


# ---------------------------------------------------------------------------
# Lowered at the issuer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("copy", ["event reached it", "no event"])
class TestLowered:
    @pytest.mark.parametrize("age", [0, 5])
    def test_row_and_request(self, issuer, copy, age):
        user = account(**STAFF)
        old = claims(user, T0)
        issuer(user, T0 + age, **NOBODY)
        if copy == "no event":
            copy_still_holds(user, **STAFF)
        got = get_or_create_user_from_jwt(old)
        assert (got.is_staff, got.is_superuser, claim_roles(got)) == (False, False, [])
        assert held(user) == NOBODY

    def test_one_role_of_two(self, issuer, copy):
        user = account(**STAFF)
        old = claims(user, T0)
        kept = {**STAFF, "is_superuser": False, "staff_roles": ["support"]}
        issuer(user, T0 + 5, **kept)
        if copy == "no event":
            copy_still_holds(user, **STAFF)
        got = get_or_create_user_from_jwt(old)
        assert claim_roles(got) == ["support"]
        assert held(user) == kept

    @pytest.mark.parametrize("path", ["/admin", "/drf"])
    @pytest.mark.parametrize("bearer", [False, True])
    def test_staff_views_refuse_at_once(self, django_capture_on_commit_callbacks, copy, path, bearer):
        user = account(**STAFF)
        token = jwt_provider.create_tokens_from_data(utils.serialize_user_to_jwt_data(user))[0]

        def status():
            if bearer:
                return Client().get(path, HTTP_AUTHORIZATION=f"Bearer {token}").status_code
            client = Client()
            client.cookies["stapel_jwt"] = token
            return client.get(path).status_code

        assert status() == 200
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False), \
                django_capture_on_commit_callbacks(execute=True):
            user.is_staff = user.is_superuser = False
            user.save()
        if copy == "no event":
            copy_still_holds(user, **STAFF)
        assert status() in (302, 403)
        assert held(user)["is_staff"] is False

    def test_websocket(self, django_capture_on_commit_callbacks, copy):
        from stapel_core.django.jwt.channels import _authenticate_token

        user = account(**STAFF)
        token = jwt_provider.create_tokens_from_data(utils.serialize_user_to_jwt_data(user))[0]
        assert _authenticate_token(token)[0].is_staff is True
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False), \
                django_capture_on_commit_callbacks(execute=True):
            user.is_staff = user.is_superuser = False
            user.save()
        if copy == "no event":
            copy_still_holds(user, **STAFF)
        got = _authenticate_token(token)[0]
        assert (got.is_staff, got.is_superuser, claim_roles(got)) == (False, False, [])


class TestTheRecord:
    def test_the_app_config_connects_the_receiver(self):
        from stapel_core.django.apps import CommonDjangoConfig

        assert "connect_privileges_broadcast()" in inspect.getsource(CommonDjangoConfig.ready)

    def test_a_first_contact_with_an_older_token(self, issuer):
        user = account(**STAFF)
        old = claims(user, T0)
        issuer(user, T0 + 5, **NOBODY)
        with patch("stapel_core.django.jwt.tombstone.tombstone_user"):
            User.objects.filter(pk=user.pk)._raw_delete("default")
        got = get_or_create_user_from_jwt(old)
        assert held(got) == NOBODY
        assert claim_roles(got) == []

    def test_at_the_issuer_the_claimed_roles_follow_it_too(self, issuer):
        user = account(**STAFF)
        old = claims(user, T0)
        issuer(user, T0 + 5, **NOBODY)
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False):
            assert claim_roles(get_or_create_user_from_jwt(old)) == []

    def test_a_promotion_reaches_a_copy_by_token(self, issuer):
        user = account(**STAFF)
        issuer(user, T0, **NOBODY)
        issuer(user, T0, **STAFF)
        new = claims(user, T0)
        copy_still_holds(user, **NOBODY)
        got = get_or_create_user_from_jwt(new)
        assert held(user) == STAFF
        assert claim_roles(got) == STAFF["staff_roles"]

    def test_a_promotion_without_a_signal_reaches_it_too(self, issuer):
        user = account()
        issuer(user, T0, **NOBODY)
        got = get_or_create_user_from_jwt(claims(user, T0 + 1, **STAFF))
        assert held(got) == STAFF

    def test_without_a_record_the_token_is_believed(self):
        user = account()
        get_or_create_user_from_jwt(claims(user, T0, **STAFF))
        assert held(user) == STAFF

    def test_a_token_without_iat_is_older(self, issuer):
        user = account(**STAFF)
        old = claims(user, T0)
        del old["iat"]
        issuer(user, T0 + 5, **NOBODY)
        get_or_create_user_from_jwt(old)
        assert held(user) == NOBODY

    @pytest.mark.parametrize("over", [{"source": "event"}, {}])
    def test_an_event_is_applied_as_sent(self, issuer, over):
        """With the source named, and from a handler that does not name it."""
        user = account()
        issuer(user, T0, **NOBODY)
        payload = {**utils.serialize_user_to_jwt_data(user), **STAFF}
        get_or_create_user_from_jwt(payload, **over)
        assert held(user) == STAFF

    def test_a_copy_publishes_nothing(self, django_capture_on_commit_callbacks):
        user = account(**STAFF)
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            user.is_staff = False
            user.save()
        assert callbacks == []

    @pytest.mark.parametrize("fields,published", [
        (None, True), (["staff_roles"], True), (["last_login"], False)])
    def test_which_saves_publish(self, issuer, fields, published):
        user = account(**STAFF)
        issuer(user, T0, update_fields=fields)
        record = revocation_cache().get(privileges._key(user.pk))
        assert record == ({**STAFF, "at": T0} if published else None)

    @pytest.mark.django_db(transaction=True)
    def test_a_rolled_back_save_publishes_nothing(self):
        user = account(**STAFF)
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False):
            with pytest.raises(RuntimeError), transaction.atomic():
                user.is_staff = False
                user.save()
                raise RuntimeError
        assert revocation_cache().get(privileges._key(user.pk)) is None

    def test_an_update_is_published_by_hand(self):
        user = account(**STAFF)
        old = claims(user, T0)
        User.objects.filter(pk=user.pk).update(**NOBODY)
        with patch.object(privileges.time, "time", return_value=T0 + 5):
            assert publish_privileges(user.pk) is True
        copy_still_holds(user, **STAFF)
        get_or_create_user_from_jwt(old)
        assert held(user) == NOBODY
        assert publish_privileges(uuid.uuid4()) is False

    @pytest.mark.parametrize("fail_open", [False, True])
    def test_an_unreachable_store(self, fail_open):
        user = account(**STAFF)
        token = claims(user, T0)
        with override_settings(STAPEL_BLACKLIST_FAIL_OPEN=fail_open), store_down():
            assert publish_privileges(user.pk) is False
            got = get_or_create_user_from_jwt(token)
            assert (got is not None) is fail_open
            seen = privileges.current_claims(token)
        assert seen["is_staff"] is fail_open


class RelatedMissing(ObjectDoesNotExist, AttributeError):
    """The shape of Django's ``RelatedObjectDoesNotExist``."""


class TestAPrivilegeWithoutAColumn:
    """A host user model may compute a privilege; the record holds its value."""

    @pytest.fixture
    def host(self):
        """Build a user model over the same table and use it at the issuer."""
        with isolate_apps("stapel_core.django.users"):
            def build(**computed):
                class Host(AbstractStapelUser):
                    locals().update({k: property(v) for k, v in computed.items()})

                    class Meta:
                        app_label = "users"
                        db_table = User._meta.db_table
                        managed = False

                post_save.connect(privileges._on_user_saved, sender=Host)
                patcher = patch("django.contrib.auth.get_user_model", return_value=Host)
                undo.extend([
                    patcher.stop,
                    lambda: post_save.disconnect(privileges._on_user_saved, sender=Host)])
                patcher.start()
                return Host

            undo = []
            yield build
            for step in undo:
                step()

    @staticmethod
    def names(user):
        return [name for name in user.bio.split(",") if name]

    def test_roles(self, issuer, host):
        Host = host(staff_roles=self.names)
        assert "staff_roles" not in {f.name for f in Host._meta.concrete_fields}
        user = Host.objects.get(pk=account(is_staff=True, bio="editor,support").pk)
        old = claims(user, T0)
        assert old["staff_roles"] == ["editor", "support"]

        issuer(user, T0 + 5, first_name="New")
        assert revocation_cache().get(privileges._key(user.pk)) == {
            "is_staff": True, "is_superuser": False,
            "staff_roles": ["editor", "support"], "at": T0 + 5}
        assert privileges.current_claims(old) == old
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False):
            assert claim_roles(get_or_create_user_from_jwt(old)) == ["editor", "support"]

        issuer(user, T0 + 6, bio="support")
        assert privileges.current_claims(old)["staff_roles"] == ["support"]

    def test_is_staff_next_to_an_is_superuser_column(self, issuer, host):
        Host = host(is_staff=lambda user: "staff" in self.names(user))
        columns = {f.name for f in Host._meta.concrete_fields}
        assert "is_staff" not in columns and "is_superuser" in columns
        user = Host.objects.get(pk=account(bio="staff", staff_roles=["editor"]).pk)
        old = claims(user, T0)

        issuer(user, T0 + 5, first_name="New")
        assert privileges.current_claims(old) == old
        assert (old["is_staff"], old["is_superuser"], old["staff_roles"]) == (
            True, False, ["editor"])

        issuer(user, T0 + 6, bio="")
        lowered = privileges.current_claims(old)
        assert (lowered["is_staff"], lowered["staff_roles"]) == (False, [])

    @pytest.mark.parametrize("error", [AttributeError, RelatedMissing, ValueError])
    @pytest.mark.parametrize("name", ["is_staff", "is_superuser", "staff_roles"])
    def test_one_that_cannot_be_read_is_not_held(self, issuer, host, caplog, name, error):
        def read(user):
            if user.bio == "unreadable":
                raise error("no value")
            return STAFF[name]

        Host = host(**{name: read})
        columns = {k: v for k, v in STAFF.items() if k != name}
        user = Host.objects.get(pk=account(**columns).pk)
        old = claims(user, T0)
        assert {k: old[k] for k in STAFF} == STAFF

        issuer(user, T0 + 5, bio="unreadable")
        expected = {**STAFF, name: NOBODY[name]}
        assert revocation_cache().get(privileges._key(user.pk)) == {**expected, "at": T0 + 5}
        assert {k: privileges.current_claims(old)[k] for k in STAFF} == expected
        assert f"Cannot read {name}" in caplog.text

    def test_only_one_the_model_does_not_define_is_left_out(self):
        class Bare:
            pk = 1
            is_staff = True

            @property
            def is_superuser(self):
                raise AttributeError("no value")

        assert privileges._held_by(Bare()) == {"is_staff": True, "is_superuser": False}

    def test_a_record_does_not_limit_what_it_does_not_name(self):
        sent = dict(STAFF)
        assert privileges.capped(sent, {}) == sent
        assert privileges.capped(sent, {"is_staff": True, "is_superuser": False}) == {
            **STAFF, "is_superuser": False}
        assert privileges.capped(sent, {"is_staff": False, "is_superuser": False}) == NOBODY


class TestEventsOnly:
    @pytest.fixture(autouse=True, params=[False, "false"])
    def strict(self, request):
        with override_settings(STAPEL_JWT_TOKEN_MAY_RAISE_PRIVILEGES=request.param):
            yield

    def test_a_token_does_not_raise(self):
        user = account()
        got = get_or_create_user_from_jwt(claims(user, T0, **STAFF))
        assert held(user) == NOBODY
        assert claim_roles(got) == []

    def test_nor_on_a_new_copy(self):
        uid = str(uuid.uuid4())
        got = get_or_create_user_from_jwt(
            {"user_id": uid, "username": "new", "iat": T0, "exp": T0 + 1, **STAFF})
        assert held(got) == NOBODY

    def test_it_lowers(self):
        user = account(**STAFF)
        get_or_create_user_from_jwt(claims(user, T0, **NOBODY))
        assert held(user) == NOBODY

    def test_an_event_raises(self):
        user = account()
        get_or_create_user_from_jwt(
            {**utils.serialize_user_to_jwt_data(user), **STAFF}, source="event")
        assert held(user) == STAFF


class TestCost:
    @pytest.mark.parametrize("fields,extra", [({}, 0), (STAFF, 1)], ids=["person", "staff"])
    def test_a_request(self, fields, extra):
        user = account(**fields)
        data = claims(user, T0)
        get_or_create_user_from_jwt(data)
        with CaptureQueriesContext(connection) as queries, store_reads() as reads:
            get_or_create_user_from_jwt(data)
        assert reads.count("user_privileges") == extra
        assert sorted(set(reads) - {"user_privileges"}) == [
            "user_blacklisted", "user_deactivated", "user_deleted"]
        assert len([q for q in queries if '"users"' in q["sql"] and "UPDATE" in q["sql"]]) == 0


