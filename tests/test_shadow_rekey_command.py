"""``manage.py rekey_shadow_user OLD NEW``: the repair for a restored database.

A service database restored from before an account's issuer id changed holds
the person under OLD. Their first request with NEW meets OLD's username, and
under ``keep_both`` the token seam creates a second, empty row under NEW. The
command moves the person onto NEW by RE-POINTING every row in this database
that references OLD, giving NEW OLD's username (and, on a fresh id, OLD's
columns without its privileges), and only then deleting OLD, which by then
nothing references. Nothing that belonged to OLD is deleted or nulled, and
neither id is tombstoned. Privilege and lifecycle rules are pinned in
``tests/test_shadow_rekey_safety.py``.

The related models below exist for this module only: a CASCADE, a PROTECT, a
SET_NULL foreign key, a one-to-one (a unique slot) and a many-to-many to the
user. They are registered and their tables created for the module, then
dropped and unregistered, so the rest of the suite never sees them.
"""
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, models
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from stapel_core.django.jwt.utils import get_or_create_user_from_jwt
from stapel_core.django.management.commands import rekey_shadow_user as command

User = get_user_model()
CONSUMER = dict(JWT_CREATE_USERS_FROM_TOKEN=True)

_WRITE_VERBS = ("INSERT", "UPDATE", "DELETE")


def _writes(ctx):
    return [
        q["sql"] for q in ctx.captured_queries
        if q["sql"].lstrip().upper().startswith(_WRITE_VERBS)
    ]


def _define_related_models():
    class RekeyNote(models.Model):
        owner = models.ForeignKey(
            settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
        )
        text = models.CharField(max_length=40)

        class Meta:
            app_label = "users"

    class RekeyInvoice(models.Model):
        payer = models.ForeignKey(
            settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
        )

        class Meta:
            app_label = "users"

    class RekeyComment(models.Model):
        author = models.ForeignKey(
            settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
            related_name="+",
        )

        class Meta:
            app_label = "users"

    class RekeyProfile(models.Model):
        user = models.OneToOneField(
            settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
        )
        bio = models.CharField(max_length=40, default="")

        class Meta:
            app_label = "users"

    class RekeyTeam(models.Model):
        name = models.CharField(max_length=40)
        members = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="+")

        class Meta:
            app_label = "users"

    return SimpleNamespace(
        Note=RekeyNote, Invoice=RekeyInvoice, Comment=RekeyComment,
        Profile=RekeyProfile, Team=RekeyTeam,
    )


def _unregister(*model_classes):
    registry = apps.all_models["users"]
    for model in model_classes:
        registry.pop(model._meta.model_name, None)
    apps.clear_cache()


@pytest.fixture(scope="module")
def rel(django_db_setup, django_db_blocker):
    ns = _define_related_models()
    tables = [ns.Note, ns.Invoice, ns.Comment, ns.Profile, ns.Team]
    with django_db_blocker.unblock():
        with connection.schema_editor() as editor:
            for model in tables:
                editor.create_model(model)
    try:
        yield ns
    finally:
        with django_db_blocker.unblock():
            with connection.schema_editor() as editor:
                for model in reversed(tables):
                    editor.delete_model(model)
        _unregister(*tables, ns.Team.members.through)


@pytest.fixture
def consumer():
    with override_settings(**CONSUMER):
        yield


@pytest.fixture
def tombstones():
    from stapel_core.django.jwt.tombstone import connect_deletion_tombstone

    connect_deletion_tombstone()


EARLY = datetime(2024, 1, 1, tzinfo=timezone.utc)
LATE = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _old_person(rel, username="restored"):
    old = User.objects.create_user(
        pk=uuid.uuid4(), username=username, email=f"{username}@example.com",
        password="old-secret", is_staff=True, staff_roles=["support"],
        first_name="Ada",
    )
    User.objects.filter(pk=old.pk).update(date_joined=EARLY, last_login=EARLY)
    old.refresh_from_db()
    old.groups.add(Group.objects.get_or_create(name="Staff")[0])
    old.groups.add(Group.objects.get_or_create(name="Editors")[0])
    old.user_permissions.add(Permission.objects.get(codename="view_user"))
    rel.Note.objects.create(owner=old, text="one")
    rel.Note.objects.create(owner=old, text="two")
    rel.Invoice.objects.create(payer=old)
    rel.Comment.objects.create(author=old)
    rel.Profile.objects.create(user=old, bio="old bio")
    team = rel.Team.objects.create(name="crew")
    team.members.add(old)
    return old


def _related_state(rel, *pks):
    pks = [str(p) for p in pks]
    return {
        "notes": sorted((str(n.owner_id), n.text) for n in rel.Note.objects.all()),
        "invoices": sorted(str(i.payer_id) for i in rel.Invoice.objects.all()),
        "comments": sorted(str(c.author_id) for c in rel.Comment.objects.all()),
        "profiles": sorted((str(p.user_id), p.bio) for p in rel.Profile.objects.all()),
        "members": sorted(
            str(u) for u in rel.Team.members.through.objects.values_list("user_id", flat=True)
        ),
        "users": sorted(
            (str(u.pk), u.username) for u in User.objects.filter(pk__in=pks)
        ),
    }


def _restored_db_conflict(rel):
    """OLD holds the username; the user's first request with NEW creates the
    second, empty row through the token seam (keep_both)."""
    old = _old_person(rel)
    new = uuid.uuid4()
    claims = {"user_id": str(new), "username": "restored",
              "email": "restored@example.com", "is_staff": False,
              "is_superuser": False, "is_active": True}
    created = get_or_create_user_from_jwt(dict(claims))
    assert created is not None and str(created.pk) == str(new)
    assert created.username != "restored"
    rel.Note.objects.create(owner=created, text="new-side")
    return old, str(new), claims


def _run(*args, **kwargs):
    call_command(command.Command(), *args, **kwargs)


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer", "tombstones")
class TestTheRepairAfterAKeepBothConflict:
    def test_dry_run_lists_the_plan_and_writes_nothing(self, rel, capsys):
        old, new, _ = _restored_db_conflict(rel)
        rel.Profile.objects.filter(user=old).delete()
        before = _related_state(rel, old.pk, new)

        with CaptureQueriesContext(connection) as ctx:
            _run(str(old.pk), new, "--merge-into-existing")

        out = capsys.readouterr().out
        assert ctx.captured_queries, "no query captured: the gate saw nothing"
        assert _writes(ctx) == []
        assert _related_state(rel, old.pk, new) == before
        assert "DRY RUN" in out
        assert "users.RekeyNote.owner: 2" in out
        assert "users.RekeyInvoice.payer: 1" in out
        assert "users.RekeyComment.author: 1" in out
        assert "users.RekeyTeam_members.user: 1" in out
        assert "collisions: none" in out
        assert "nothing written" in out

    def test_apply_merges_and_loses_nothing(self, rel, capsys):
        from stapel_core.django.jwt.tombstone import is_user_tombstoned

        old, new, claims = _restored_db_conflict(rel)
        rel.Profile.objects.filter(user=old).delete()
        new_password = User.objects.get(pk=new).password
        User.objects.filter(pk=new).update(last_login=LATE)

        _run(str(old.pk), new, "--apply", "--merge-into-existing")

        assert not User.objects.filter(pk=old.pk).exists()
        moved = User.objects.get(pk=new)
        assert moved.username == "restored"
        assert moved.email == "restored@example.com"
        assert moved.first_name == "Ada"
        # NEW keeps its own password, flags, roles, groups and permissions.
        assert moved.password == new_password
        assert moved.is_staff is False
        assert list(moved.staff_roles) == []
        assert moved.date_joined == EARLY
        assert moved.last_login == LATE
        assert list(moved.groups.values_list("name", flat=True)) == []
        assert list(moved.user_permissions.values_list("codename", flat=True)) == []
        state = _related_state(rel, old.pk, new)
        assert state["notes"] == sorted([(new, "one"), (new, "two"), (new, "new-side")])
        assert state["invoices"] == [new]
        assert state["comments"] == [new]
        assert state["members"] == [new]
        assert is_user_tombstoned(str(old.pk)) is False
        assert is_user_tombstoned(new) is False

        with CaptureQueriesContext(connection) as ctx:
            again = get_or_create_user_from_jwt(dict(claims))
        assert str(again.pk) == new
        assert not [q for q in _writes(ctx) if q.lstrip().upper().startswith("INSERT")]
        assert User.objects.filter(username="restored").count() == 1

    def test_an_existing_target_needs_the_flag(self, rel):
        old, new, _ = _restored_db_conflict(rel)
        before = _related_state(rel, old.pk, new)

        with pytest.raises(CommandError, match="--merge-into-existing"):
            _run(str(old.pk), new, "--apply")

        assert _related_state(rel, old.pk, new) == before

    def test_the_name_of_an_erased_row_is_not_carried_over(self, rel):
        from stapel_core.gdpr.identity import erase_subject

        old = User.objects.create_user(username="was", email="was@example.com")
        new = User.objects.create_user(username="living", email="living@example.com")
        erase_subject("account", str(old.pk))

        _run(str(old.pk), str(new.pk), "--apply", "--merge-into-existing")

        assert not User.objects.filter(pk=old.pk).exists()
        assert User.objects.get(pk=new.pk).username == "living"
        assert get_or_create_user_from_jwt({
            "user_id": str(new.pk), "username": "living",
            "email": "living@example.com", "is_active": True,
        }).pk == new.pk

    def test_a_unique_slot_held_by_both_aborts_and_changes_nothing(self, rel, capsys):
        old, new, _ = _restored_db_conflict(rel)
        rel.Profile.objects.create(user_id=new, bio="new bio")
        before = _related_state(rel, old.pk, new)

        _run(str(old.pk), new, "--merge-into-existing")
        dry = capsys.readouterr().out
        assert "users_rekeyprofile" in dry and "OLD 1, NEW 1" in dry

        with pytest.raises(CommandError) as info:
            _run(str(old.pk), new, "--apply", "--merge-into-existing")

        message = str(info.value)
        assert "users_rekeyprofile" in message
        assert "user" in message
        assert "OLD 1, NEW 1" in message
        assert _related_state(rel, old.pk, new) == before
        assert User.objects.filter(pk=old.pk).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer", "tombstones")
class TestMovingOntoAFreshId:
    def test_every_relation_is_repointed_and_nothing_deleted(self, rel):
        from stapel_core.django.jwt.tombstone import is_user_tombstoned

        old = _old_person(rel)
        new = str(uuid.uuid4())

        _run(str(old.pk), new, "--apply")

        assert not User.objects.filter(pk=old.pk).exists()
        moved = User.objects.get(pk=new)
        assert (moved.username, moved.email, moved.first_name) == (
            "restored", "restored@example.com", "Ada")
        assert not moved.has_usable_password()
        assert (moved.is_staff, list(moved.staff_roles)) == (False, [])
        assert moved.date_joined == EARLY
        assert list(moved.groups.values_list("name", flat=True)) == []
        assert list(moved.user_permissions.values_list("codename", flat=True)) == []
        state = _related_state(rel, old.pk, new)
        assert state["notes"] == [(new, "one"), (new, "two")]
        assert state["invoices"] == [new]
        assert state["comments"] == [new]
        assert state["profiles"] == [(new, "old bio")]
        assert state["members"] == [new]
        assert is_user_tombstoned(str(old.pk)) is False
        assert is_user_tombstoned(new) is False

    def test_the_refusal_memory_is_cleared_for_both_ids(self, rel):
        from stapel_core.django.users import shadow

        old = _old_person(rel)
        new = str(uuid.uuid4())
        for uid in (str(old.pk), new):
            shadow.remember_shadow_refusal("token", uid)
            shadow.remember_shadow_refusal("event", uid)

        _run(str(old.pk), new, "--apply")

        for uid in (str(old.pk), new):
            assert not shadow.shadow_refusal_cached("token", uid)
            assert not shadow.shadow_refusal_cached("event", uid)

    def test_a_failure_midway_changes_nothing(self, rel):
        old = _old_person(rel)
        new = str(uuid.uuid4())
        before = _related_state(rel, old.pk, new)
        old_row = User.objects.filter(pk=old.pk).values().get()

        with mock.patch.object(
            command, "_delete_old_row", side_effect=RuntimeError("boom")
        ), pytest.raises(CommandError, match="nothing was changed"):
            _run(str(old.pk), new, "--apply")

        assert _related_state(rel, old.pk, new) == before
        assert User.objects.filter(pk=old.pk).values().get() == old_row
        assert not User.objects.filter(pk=new).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("rel")
class TestCleanRefusals:
    def _old(self):
        return str(User.objects.create_user(pk=uuid.uuid4(), username="o").pk)

    @pytest.mark.parametrize("bad", ["not-a-uuid", "", "123"])
    def test_a_non_uuid_id(self, consumer, bad):
        with pytest.raises(CommandError, match="not a valid"):
            _run(self._old(), bad, "--apply")
        with pytest.raises(CommandError, match="not a valid"):
            _run(bad, str(uuid.uuid4()), "--apply")

    def test_the_same_id_in_another_spelling(self, consumer):
        old = self._old()
        with pytest.raises(CommandError, match="same"):
            _run(old, old.upper(), "--apply")

    def test_a_missing_old_row(self, consumer):
        with pytest.raises(CommandError, match="no user row"):
            _run(str(uuid.uuid4()), str(uuid.uuid4()), "--apply")

    def test_the_issuer(self):
        old = self._old()
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False), \
                pytest.raises(CommandError, match="consumer"):
            _run(old, str(uuid.uuid4()), "--apply")
        assert User.objects.filter(pk=old).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("rel", "consumer")
class TestLifecycleOfTheTarget:
    def test_a_tombstoned_target_is_refused_without_the_flag(self, rel, capsys):
        from stapel_core.django.jwt.tombstone import tombstone_user

        old = _old_person(rel)
        new = str(uuid.uuid4())
        tombstone_user(new)

        _run(str(old.pk), new)
        assert "deleted at the issuer" in capsys.readouterr().out
        with pytest.raises(CommandError, match="--force-lifecycle"):
            _run(str(old.pk), new, "--apply")
        assert User.objects.filter(pk=old.pk).exists()

        _run(str(old.pk), new, "--apply", "--force-lifecycle")
        assert User.objects.filter(pk=new).exists()

    def test_a_deactivated_target_is_refused_without_the_flag(self, rel):
        from stapel_core.django.jwt.deactivation import deactivate_user

        old = _old_person(rel)
        new = str(uuid.uuid4())
        deactivate_user(new)

        with pytest.raises(CommandError, match="deactivated"):
            _run(str(old.pk), new, "--apply")
        assert User.objects.filter(pk=old.pk).exists()

    def test_a_locally_inactive_target_is_refused_without_the_flag(self, rel):
        old = _old_person(rel)
        new = User.objects.create_user(pk=uuid.uuid4(), username="n", is_active=False)

        with pytest.raises(CommandError, match="inactive"):
            _run(str(old.pk), str(new.pk), "--apply", "--merge-into-existing")
        assert User.objects.filter(pk=old.pk).exists()


@pytest.fixture
def unsupported_relation(rel):
    class RekeyHandle(models.Model):
        login = models.ForeignKey(
            settings.AUTH_USER_MODEL, to_field="username",
            on_delete=models.CASCADE, related_name="+",
        )

        class Meta:
            app_label = "users"

    try:
        yield RekeyHandle
    finally:
        _unregister(RekeyHandle)


@pytest.mark.django_db
@pytest.mark.usefixtures("consumer")
def test_a_relation_not_on_the_primary_key_aborts(rel, unsupported_relation, capsys):
    old = _old_person(rel)
    new = str(uuid.uuid4())
    before = _related_state(rel, old.pk, new)

    _run(str(old.pk), new)
    assert "users.RekeyHandle.login" in capsys.readouterr().out

    with pytest.raises(CommandError, match="unsupported"):
        _run(str(old.pk), new, "--apply")
    assert _related_state(rel, old.pk, new) == before
