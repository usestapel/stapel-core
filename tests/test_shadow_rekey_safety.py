"""``rekey_shadow_user``: what a move may and may not carry, and what it may
not lose.

* MERGE (NEW has a row): NEW keeps its own flags, staff roles, password,
  ``is_active``, email, phone, groups and permissions. From OLD it takes the
  username and, where NEW's is empty, the display fields; ``date_joined`` the
  earlier, ``last_login`` the later. ``--carry-privileges`` adds OLD's flags,
  roles, groups and permissions (never the password or ``is_active``).
* FRESH (NEW has no row): NEW is OLD's copy without privileges, groups,
  permissions or a usable password unless ``--carry-privileges`` /
  ``--carry-password``; an inactive OLD needs ``--keep-inactive`` or
  ``--activate``.
* The dry run prints both rows side by side (email masked) and the outcome
  per column.
* A row written for OLD while the command runs is re-pointed or the move
  aborts; it is never cascaded away or nulled.
* What the command cannot see (generic relations, plain id columns) is
  counted and printed; a registered re-pointer moves it.
* A unique column on the user table the command was not told about does not
  break the fresh path, and a failure prints no database values.
"""
import threading
import uuid
from datetime import datetime, timezone
from unittest import mock

import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, connections, models
from django.test import override_settings

from stapel_core.django.jwt.utils import get_or_create_user_from_jwt, resolve_jwt_user
from stapel_core.django.management.commands import rekey_shadow_user as command
from stapel_core.django.users import rekey

User = get_user_model()
CONSUMER = dict(JWT_CREATE_USERS_FROM_TOKEN=True)
AUM = settings.AUTH_USER_MODEL
Y2020, Y2021 = datetime(2020, 1, 1, tzinfo=timezone.utc), datetime(2021, 1, 1, tzinfo=timezone.utc)
Y2024, Y2025 = datetime(2024, 1, 1, tzinfo=timezone.utc), datetime(2025, 1, 1, tzinfo=timezone.utc)

requires_postgres = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs a real Postgres: set STAPEL_TEST_DATABASE_URL (MODULE.md)",
)


def _define():
    class SafeDoc(models.Model):
        owner = models.ForeignKey(AUM, on_delete=models.CASCADE, related_name="+")
        slug = models.CharField(max_length=20, default="d")

        class Meta:
            app_label = "users"

    class SafeNote(models.Model):
        owner = models.ForeignKey(AUM, null=True, on_delete=models.SET_NULL, related_name="+")

        class Meta:
            app_label = "users"

    class SafeGfk(models.Model):
        content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, related_name="+")
        object_id = models.CharField(max_length=40)
        target = GenericForeignKey("content_type", "object_id")

        class Meta:
            app_label = "users"

    class SafePlain(models.Model):
        user_id = models.UUIDField()

        class Meta:
            app_label = "users"

    return [SafeDoc, SafeNote, SafeGfk, SafePlain]


@pytest.fixture(scope="module")
def M(django_db_setup, django_db_blocker):
    ms = _define()
    with django_db_blocker.unblock():
        with connection.schema_editor() as editor:
            for m in ms:
                editor.create_model(m)
    try:
        yield {m.__name__: m for m in ms}
    finally:
        with django_db_blocker.unblock():
            with connection.schema_editor() as editor:
                for m in reversed(ms):
                    editor.delete_model(m)
        registry = apps.all_models["users"]
        for m in ms:
            registry.pop(m._meta.model_name, None)
        apps.clear_cache()


@pytest.fixture(autouse=True)
def consumer():
    with override_settings(**CONSUMER):
        yield


def _run(*args):
    call_command(command.Command(), *[str(a) for a in args])


def _out(capsys, *args):
    capsys.readouterr()
    _run(*args)
    return capsys.readouterr().out


def _stale_admin(M):
    stale = User.objects.create_user(
        pk=uuid.uuid4(), username="admin", email="admin@corp.example",
        password="OldAdminPass1!", is_staff=True, is_superuser=True,
        staff_roles=["support"], first_name="Ada",
    )
    stale.groups.add(Group.objects.get_or_create(name="Staff")[0])
    stale.user_permissions.add(Permission.objects.get(codename="view_user"))
    User.objects.filter(pk=stale.pk).update(date_joined=Y2020, last_login=Y2021)
    M["SafeDoc"].objects.create(owner=stale)
    return stale


def _live_account(username="admin", email="mallory@example.com"):
    live_id = uuid.uuid4()
    live = get_or_create_user_from_jwt({"user_id": str(live_id), "username": username,
                                        "email": email, "is_staff": False,
                                        "is_superuser": False})
    assert live is not None and live.username != username
    live.groups.add(Group.objects.get_or_create(name="Own")[0])
    User.objects.filter(pk=live_id).update(date_joined=Y2024, last_login=Y2025)
    return live_id


def _groups(u):
    return sorted(u.groups.values_list("name", flat=True))


@pytest.mark.django_db
class TestMergeKeepsTheLiveAccountsPrivileges:
    """N1: the reviewer's escalation scenario."""

    def test_new_keeps_everything_but_the_name(self, M):
        stale = _stale_admin(M)
        live_id = _live_account()

        _run(stale.pk, live_id, "--apply", "--merge-into-existing")

        m = User.objects.get(pk=live_id)
        assert m.username == "admin"
        assert m.email == "mallory@example.com"
        assert (m.is_staff, m.is_superuser, list(m.staff_roles)) == (False, False, [])
        assert m.is_active is True
        assert not m.has_usable_password()
        assert not m.check_password("OldAdminPass1!")
        assert _groups(m) == ["Own"]
        assert m.user_permissions.count() == 0
        assert m.first_name == "Ada"  # NEW's was empty
        assert (m.date_joined, m.last_login) == (Y2020, Y2025)
        assert M["SafeDoc"].objects.filter(owner_id=live_id).count() == 1
        assert not User.objects.filter(pk=stale.pk).exists()

        get_or_create_user_from_jwt({"user_id": str(live_id), "username": "admin",
                                     "email": "mallory@example.com"})
        m = User.objects.get(pk=live_id)
        assert (m.is_staff, m.is_superuser, _groups(m), m.has_usable_password()) == (
            False, False, ["Own"], False)

    def test_a_display_field_new_has_is_kept(self, M):
        stale = _stale_admin(M)
        live_id = _live_account()
        User.objects.filter(pk=live_id).update(first_name="Bea")

        _run(stale.pk, live_id, "--apply", "--merge-into-existing")

        assert User.objects.get(pk=live_id).first_name == "Bea"

    def test_carry_privileges_adds_flags_roles_groups_permissions(self, M, capsys):
        stale = _stale_admin(M)
        live_id = _live_account()

        out = _out(capsys, stale.pk, live_id, "--apply", "--merge-into-existing",
                   "--carry-privileges")

        m = User.objects.get(pk=live_id)
        assert (m.is_staff, m.is_superuser, list(m.staff_roles)) == (True, True, ["support"])
        assert _groups(m) == ["Own", "Staff"]
        assert m.user_permissions.count() == 1
        assert not m.has_usable_password()
        assert m.email == "mallory@example.com"
        assert "--carry-privileges" in out and "!!" in out

    @pytest.mark.parametrize("flag", ["--carry-password", "--keep-inactive", "--activate"])
    def test_fresh_only_flags_are_refused_on_merge(self, M, flag):
        stale = _stale_admin(M)
        live_id = _live_account()
        with pytest.raises(CommandError, match="no row"):
            _run(stale.pk, live_id, "--apply", "--merge-into-existing", flag)
        assert User.objects.filter(pk=stale.pk).exists()


@pytest.mark.django_db
class TestTheDryRunShowsBothRows:
    def test_merge_table(self, M, capsys):
        stale = _stale_admin(M)
        live_id = _live_account()

        out = _out(capsys, stale.pk, live_id, "--merge-into-existing")

        assert "admin@corp.example" not in out and "mallory@example.com" not in out
        assert "a***@corp.example" in out and "m***@example.com" in out
        lines = {line.split()[0]: line for line in out.splitlines()
                 if line.startswith("  ") and line.split()}
        for column in ("username", "email", "is_active", "is_staff", "is_superuser",
                       "staff_roles", "usable_password", "groups", "permissions"):
            assert column in lines, column
        assert lines["username"].rstrip().endswith("taken from OLD")
        assert lines["is_staff"].rstrip().endswith("kept from NEW")
        assert lines["usable_password"].rstrip().endswith("kept from NEW")
        assert "OLD's dropped" in lines["groups"]
        assert "nothing written" in out

    def test_fresh_table_and_password_notice(self, M, capsys):
        stale = _stale_admin(M)
        out = _out(capsys, stale.pk, uuid.uuid4())
        lines = {line.split()[0]: line for line in out.splitlines()
                 if line.startswith("  ") and line.split()}
        assert lines["is_staff"].rstrip().endswith("dropped")
        assert lines["email"].rstrip().endswith("taken from OLD")
        assert "--carry-password" in lines["usable_password"]
        assert "usable password" in out


@pytest.mark.django_db
class TestFreshDefaults:
    def test_no_privileges_no_password(self, M):
        stale = _stale_admin(M)
        new = uuid.uuid4()

        _run(stale.pk, new, "--apply")

        m = User.objects.get(pk=new)
        assert (m.username, m.email, m.first_name) == ("admin", "admin@corp.example", "Ada")
        assert (m.is_staff, m.is_superuser, list(m.staff_roles)) == (False, False, [])
        assert _groups(m) == [] and m.user_permissions.count() == 0
        assert not m.has_usable_password()
        assert m.is_active is True
        assert m.date_joined == Y2020

    def test_carry_flags(self, M):
        stale = _stale_admin(M)
        new = uuid.uuid4()

        _run(stale.pk, new, "--apply", "--carry-privileges", "--carry-password")

        m = User.objects.get(pk=new)
        assert (m.is_staff, m.is_superuser, list(m.staff_roles)) == (True, True, ["support"])
        assert _groups(m) == ["Staff"] and m.user_permissions.count() == 1
        assert m.check_password("OldAdminPass1!")


@pytest.mark.django_db
class TestAnInactiveOld:
    """N2."""

    def _inactive_old(self):
        return User.objects.create_user(pk=uuid.uuid4(), username="sleepy", is_active=False)

    def test_merge_keeps_new_active(self, M):
        old = self._inactive_old()
        nid = uuid.uuid4()
        get_or_create_user_from_jwt({"user_id": str(nid), "username": "sleepy"})

        _run(old.pk, nid, "--apply", "--merge-into-existing")

        user, reason = resolve_jwt_user({"user_id": str(nid), "username": "sleepy"})
        assert reason is None and user.username == "sleepy" and user.is_active

    def test_fresh_needs_a_choice(self, M, capsys):
        old = self._inactive_old()
        nid = uuid.uuid4()
        out = _out(capsys, old.pk, nid)
        assert "WARNING" in out and "inactive" in out
        with pytest.raises(CommandError, match="--keep-inactive"):
            _run(old.pk, nid, "--apply")
        assert not User.objects.filter(pk=nid).exists()
        with pytest.raises(CommandError):
            _run(old.pk, nid, "--apply", "--keep-inactive", "--activate")

    @pytest.mark.parametrize("flag,active", [("--keep-inactive", False), ("--activate", True)])
    def test_fresh_with_a_choice(self, M, flag, active):
        old = self._inactive_old()
        nid = uuid.uuid4()
        _run(old.pk, nid, "--apply", flag)
        assert User.objects.get(pk=nid).is_active is active


def _late_row_repointer(model, owner_pk):
    """A re-pointer that, instead of moving anything, writes a row for OLD
    after the foreign keys were moved: the row the move did not plan for."""
    def repoint(old_pk, new_pk, using):
        model.objects.using(using).create(owner_id=owner_pk)
        return 0
    return dict(count=lambda old_pk, using: 0, repoint=repoint)


@pytest.mark.django_db
class TestALateRowForOld:
    """N3, one connection: the deletion collector sees it, the move aborts."""

    @pytest.mark.parametrize("model", ["SafeDoc", "SafeNote"])
    def test_abort_names_the_model_and_changes_nothing(self, M, model):
        old = User.objects.create_user(pk=uuid.uuid4(), username="lr_old")
        M["SafeDoc"].objects.create(owner=old)
        new = uuid.uuid4()
        rekey.register_user_repointer("late", **_late_row_repointer(M[model], old.pk))
        try:
            with pytest.raises(CommandError, match=f"users.{model}"):
                _run(old.pk, new, "--apply")
        finally:
            rekey.unregister_user_repointer("late")
        assert User.objects.filter(pk=old.pk).exists()
        assert not User.objects.filter(pk=new).exists()
        assert M["SafeDoc"].objects.filter(owner_id=old.pk).count() == 1
        assert not M[model].objects.filter(owner_id__isnull=True).exists()


@requires_postgres
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("model", ["SafeDoc", "SafeNote"])
def test_a_late_row_from_another_connection_is_never_lost(M, model):
    """N3, two connections (PostgreSQL): a row for OLD inserted by another
    connection while the move runs waits for the move; it is then refused
    by the foreign key (OLD is gone) or lands re-pointed. It is never
    cascaded away or nulled while the command reports success."""
    old = User.objects.create_user(pk=uuid.uuid4(), username=f"late_{model}")
    M["SafeDoc"].objects.create(owner=old)
    new = uuid.uuid4()
    real = command._delete_old_row
    seen = {}

    def other():
        try:
            seen["pk"] = M[model].objects.create(owner_id=old.pk).pk
        except IntegrityError as exc:
            seen["error"] = type(exc).__name__
        finally:
            connections.close_all()

    thread = threading.Thread(target=other)

    def late(o, using):
        thread.start()
        thread.join(1.5)
        seen["blocked"] = thread.is_alive()
        return real(o, using)

    with mock.patch.object(command, "_delete_old_row", late):
        try:
            _run(old.pk, new, "--apply")
            seen["command"] = "OK"
        except CommandError as exc:
            seen["command"] = f"refused: {exc}"
    thread.join(20)
    assert not thread.is_alive()
    row = M[model].objects.filter(pk=seen.get("pk")).values("owner_id").first() \
        if "pk" in seen else None
    if "pk" in seen:
        # The writer's row exists: it must be on NEW (or on OLD if the move
        # aborted), never gone and never nulled.
        assert row is not None, seen
        expected = str(new) if seen["command"] == "OK" else str(old.pk)
        assert str(row["owner_id"]) == expected, seen
    else:
        assert seen.get("error") == "IntegrityError", seen
    # The other connection's write waited on the move's row lock.
    assert seen.get("blocked") is True, seen


@pytest.mark.django_db
class TestWhatTheCommandCannotSee:
    """N5."""

    @pytest.fixture
    def unseen(self, M):
        old = User.objects.create_user(pk=uuid.uuid4(), username="unseen")
        ct = ContentType.objects.get_for_model(User)
        M["SafeGfk"].objects.create(content_type=ct, object_id=str(old.pk))
        M["SafePlain"].objects.create(user_id=old.pk)
        return old

    def test_dry_run_and_apply_name_them(self, M, unseen, capsys):
        new = uuid.uuid4()
        dry = _out(capsys, unseen.pk, new)
        applied = _out(capsys, unseen.pk, new, "--apply")
        for out in (dry, applied):
            assert "not moved" in out
            assert "users.SafeGfk.object_id (generic relation): 1" in out
            assert "users.SafePlain.user_id (heuristic: name): 1" in out
            assert "LIMITS:" in out
        assert M["SafePlain"].objects.get().user_id == unseen.pk

    def test_a_registered_column_is_moved_and_shown(self, M, unseen, capsys):
        new = uuid.uuid4()
        rekey.register_user_id_column(M["SafePlain"], "user_id")
        rekey.register_generic_user_relation(M["SafeGfk"])
        try:
            dry = _out(capsys, unseen.pk, new)
            _run(unseen.pk, new, "--apply")
        finally:
            rekey.unregister_user_repointer("users.SafePlain.user_id")
            rekey.unregister_user_repointer("users.SafeGfk.object_id")
        assert "registered re-pointers:" in dry
        assert "  users.SafePlain.user_id: 1" in dry
        assert "  users.SafeGfk.object_id: 1" in dry
        assert "(heuristic: name)" not in dry
        assert M["SafePlain"].objects.get().user_id == new
        assert M["SafeGfk"].objects.get().object_id == str(new)

    def test_a_failing_repointer_changes_nothing(self, M, unseen):
        new = uuid.uuid4()

        def boom(old_pk, new_pk, using):
            raise RuntimeError("boom")

        rekey.register_user_repointer("boom", count=lambda o, u: 1, repoint=boom)
        try:
            with pytest.raises(CommandError, match="nothing was changed"):
                _run(unseen.pk, new, "--apply")
        finally:
            rekey.unregister_user_repointer("boom")
        assert User.objects.filter(pk=unseen.pk).exists()
        assert not User.objects.filter(pk=new).exists()

    def test_registration_is_idempotent_and_refuses_a_second_meaning(self):
        def count(o, u):
            return 0

        def repoint(o, n, u):
            return 0

        try:
            first = rekey.register_user_repointer("dup", count=count, repoint=repoint)
            assert rekey.register_user_repointer("dup", count=count, repoint=repoint) is first
            with pytest.raises(ValueError):
                rekey.register_user_repointer("dup", count=count, repoint=lambda o, n, u: 1)
        finally:
            rekey.unregister_user_repointer("dup")


@pytest.mark.django_db
class TestAnUndeclaredUniqueColumn:
    """N6. The suite's user model cannot be swapped per test, so the extra
    unique column is simulated with a database-level unique index on the
    existing ``oauth_id`` column, which the model does not declare unique."""

    @pytest.fixture
    def oauth_unique(self):
        with connection.cursor() as cur:
            cur.execute('CREATE UNIQUE INDEX users_oauth_uniq_t ON "users" (oauth_id)')

    def test_the_fresh_path_moves_it(self, M, oauth_unique):
        old = User.objects.create_user(pk=uuid.uuid4(), username="oa", oauth_id="oauth-123")
        new = uuid.uuid4()

        _run(old.pk, new, "--apply")

        assert User.objects.get(pk=new).oauth_id == "oauth-123"
        assert not User.objects.filter(pk=old.pk).exists()

    def test_a_failure_prints_no_values(self, M):
        with connection.cursor() as cur:
            cur.execute('CREATE UNIQUE INDEX safedoc_hidden_t ON "users_safedoc" (owner_id, slug)')
        old = User.objects.create_user(pk=uuid.uuid4(), username="dv_old")
        new = User.objects.create_user(pk=uuid.uuid4(), username="dv_new")
        M["SafeDoc"].objects.create(owner=old, slug="same-secret-slug")
        M["SafeDoc"].objects.create(owner=new, slug="same-secret-slug")
        with pytest.raises(CommandError) as info:
            _run(old.pk, new.pk, "--apply", "--merge-into-existing")
        message = str(info.value)
        assert "safedoc_hidden_t" in message or "users_safedoc" in message
        assert "same-secret-slug" not in message
        assert "Key (" not in message and "DETAIL" not in message
        assert User.objects.filter(pk=old.pk).exists()
