"""``rekey_shadow_user``: registration, sync feeds, names, and dry run = apply.

* ``register_user_id_column`` / ``register_generic_user_relation`` called
  again for the same target under the same name are no-ops (an
  ``AppConfig.ready()`` that runs twice); a different target raises.
* A moved row of a ``RevisionMixin`` model gets a new revision, so
  ``get_changes_since(cursor)`` returns it; ``post_repoint`` is sent once per
  relation after commit, never on a dry run or an aborted move.
* A username of the reserved shape is never carried onto NEW: a MERGE keeps
  NEW's username, a FRESH copy takes NEW's own reserved name.
* The FRESH parking name is random, so no existing row can block it.
* A registered re-pointer that raises is a clean refusal naming it.
* Whatever ``--apply`` refuses for a reason known in advance, the dry run
  reports; the dry run's "after" column is what ``--apply`` stores.
* A lock timeout, deadlock or serialization failure is a clean refusal that
  says a re-run is safe; ``--lock-timeout`` bounds the wait (PostgreSQL).
* A char column registered as a user id matches the dashed and the 32-hex
  form of the id.
"""
import itertools
import re
import threading
import time
import uuid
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
from django.db import OperationalError, connection, connections, models, transaction
from django.test import override_settings

from stapel_core.django.management.commands import rekey_shadow_user as command
from stapel_core.django.models import RevisionMixin
from stapel_core.django.users import rekey
from stapel_core.django.users.shadow import shadow_reserved_username
from stapel_core.signals import post_repoint

User = get_user_model()
AUM = settings.AUTH_USER_MODEL

requires_postgres = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs a real Postgres: set STAPEL_TEST_DATABASE_URL (MODULE.md)",
)


def _define():
    class HardRevDoc(RevisionMixin):
        owner = models.ForeignKey(AUM, on_delete=models.CASCADE, related_name="+")

        class Meta:
            app_label = "users"

    class HardRevRef(RevisionMixin):
        actor_ref = models.UUIDField(null=True)

        class Meta:
            app_label = "users"

    class HardCharRef(models.Model):
        actor_ref = models.CharField(max_length=40)

        class Meta:
            app_label = "users"

    class HardGfk(models.Model):
        content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, related_name="+")
        object_id = models.CharField(max_length=40)
        target = GenericForeignKey("content_type", "object_id")

        class Meta:
            app_label = "users"

    return [HardRevDoc, HardRevRef, HardCharRef, HardGfk]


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
    with override_settings(JWT_CREATE_USERS_FROM_TOKEN=True):
        yield


@pytest.fixture
def clean_registry():
    before = {e.name for e in rekey.user_repointers()}
    yield
    for entry in rekey.user_repointers():
        if entry.name not in before:
            rekey.unregister_user_repointer(entry.name)


def _run(*args):
    call_command(command.Command(), *[str(a) for a in args])


def _out(capsys, *args):
    capsys.readouterr()
    _run(*args)
    return capsys.readouterr().out


def _try(capsys, *args):
    capsys.readouterr()
    try:
        _run(*args)
        error = None
    except CommandError as exc:
        error = str(exc)
    return capsys.readouterr().out, error


def _table(out):
    rows, grab = {}, False
    for line in out.splitlines():
        if line.startswith("columns (email masked)"):
            grab = True
            continue
        if grab:
            if not line.startswith("  ") or line.strip().startswith(("every other", "display")):
                break
            parts = re.split(r"\s{2,}", line.strip())
            if parts[0] != "column":
                rows[parts[0]] = parts
    return rows


def _user(username=None, **extra):
    return User.objects.create_user(pk=uuid.uuid4(),
                                    username=username or f"u_{uuid.uuid4().hex[:8]}", **extra)


@pytest.mark.django_db
@pytest.mark.usefixtures("clean_registry")
class TestRegistrationIsIdempotent:
    """F2."""

    def test_a_column_registered_twice(self, M):
        first = rekey.register_user_id_column(M["HardCharRef"], "actor_ref")
        again = rekey.register_user_id_column(M["HardCharRef"], "actor_ref")
        assert again is first
        assert [e.name for e in rekey.user_repointers()].count("users.HardCharRef.actor_ref") == 1

    def test_a_generic_relation_registered_twice(self, M):
        first = rekey.register_generic_user_relation(M["HardGfk"])
        assert rekey.register_generic_user_relation(M["HardGfk"]) is first

    def test_a_different_target_under_the_same_name_raises(self, M):
        rekey.register_user_id_column(M["HardCharRef"], "actor_ref", name="actor")
        with pytest.raises(ValueError, match="actor"):
            rekey.register_user_id_column(M["HardRevRef"], "actor_ref", name="actor")
        with pytest.raises(ValueError, match="actor"):
            rekey.register_generic_user_relation(M["HardGfk"], name="actor")
        with pytest.raises(ValueError, match="actor"):
            rekey.register_user_repointer("actor", count=lambda o, u: 0,
                                          repoint=lambda o, n, u: 0)


@pytest.mark.django_db
@pytest.mark.usefixtures("clean_registry")
class TestMovedRowsReachTheSyncFeed:
    """F3."""

    def test_a_foreign_key_row_gets_a_new_revision(self, M):
        Doc = M["HardRevDoc"]
        old = _user()
        bystander = _user()
        moved = [Doc.objects.create(owner=old) for _ in range(3)]
        Doc.objects.create(owner=bystander)
        cursor = Doc.get_max_revision()
        new = uuid.uuid4()

        _run(old.pk, new, "--apply")

        changes = list(Doc.get_changes_since(cursor))
        assert sorted(c.pk for c in changes) == sorted(d.pk for d in moved)
        assert all(str(c.owner_id) == str(new) for c in changes)
        revisions = [c.revision for c in changes]
        assert sorted(revisions) == list(range(cursor + 1, cursor + 4))

    def test_a_registered_column_row_gets_a_new_revision(self, M):
        Ref = M["HardRevRef"]
        rekey.register_user_id_column(Ref, "actor_ref")
        old = _user()
        row = Ref.objects.create(actor_ref=old.pk)
        Ref.objects.create(actor_ref=uuid.uuid4())
        cursor = Ref.get_max_revision()
        new = uuid.uuid4()

        _run(old.pk, new, "--apply")

        assert [(c.pk, c.actor_ref) for c in Ref.get_changes_since(cursor)] == [(row.pk, new)]

    def test_post_repoint_is_sent_after_commit_once_per_relation(
            self, M, django_capture_on_commit_callbacks):
        Doc, Ref = M["HardRevDoc"], M["HardRevRef"]
        rekey.register_user_id_column(Ref, "actor_ref")
        old = _user()
        Doc.objects.create(owner=old)
        Doc.objects.create(owner=old)
        Ref.objects.create(actor_ref=old.pk)
        new = uuid.uuid4()
        sent = []

        def receiver(sender, **kwargs):
            sent.append((sender, kwargs["label"], kwargs["field"], str(kwargs["old_id"]),
                         str(kwargs["new_id"]), kwargs["rows"]))

        post_repoint.connect(receiver)
        try:
            with django_capture_on_commit_callbacks(execute=False) as callbacks:
                _run(old.pk, new, "--apply")
            assert sent == []  # nothing before the commit
            for callback in callbacks:
                callback()
        finally:
            post_repoint.disconnect(receiver)
        assert sorted(sent, key=lambda s: s[1]) == [
            (Doc, "users.HardRevDoc.owner", "owner", str(old.pk), str(new), 2),
            (Ref, "users.HardRevRef.actor_ref", "actor_ref", str(old.pk), str(new), 1),
        ]

    def test_no_signal_on_a_dry_run_or_an_aborted_move(
            self, M, django_capture_on_commit_callbacks):
        Doc = M["HardRevDoc"]
        old = _user()
        Doc.objects.create(owner=old)
        rekey.register_user_repointer(
            "boom", count=lambda o, u: 0,
            repoint=mock.Mock(side_effect=RuntimeError("no")))
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            _run(old.pk, uuid.uuid4())
            with pytest.raises(CommandError, match="boom"):
                _run(old.pk, uuid.uuid4(), "--apply")
        assert callbacks == []
        assert Doc.objects.filter(owner_id=old.pk).count() == 1


@pytest.mark.django_db
class TestAReservedShapedOldUsername:
    """F5."""

    @pytest.mark.parametrize("whose", ["own", "another"])
    def test_merge_keeps_news_username(self, M, capsys, whose):
        old_pk = uuid.uuid4()
        name = shadow_reserved_username(old_pk if whose == "own" else uuid.uuid4())
        User.objects.create_user(pk=old_pk, username=name)
        new = _user("realname")

        out = _out(capsys, old_pk, new.pk, "--merge-into-existing")
        assert _table(out)["username"][3:] == ["realname", "kept from NEW (OLD's has the reserved shape)"]
        _run(old_pk, new.pk, "--apply", "--merge-into-existing")

        assert User.objects.get(pk=new.pk).username == "realname"
        assert not User.objects.filter(username=name).exists()

    def test_fresh_takes_news_own_reserved_name(self, M, capsys):
        old_pk, new = uuid.uuid4(), uuid.uuid4()
        User.objects.create_user(pk=old_pk, username=shadow_reserved_username(old_pk))

        out = _out(capsys, old_pk, new)
        assert _table(out)["username"][3] == shadow_reserved_username(new)
        _run(old_pk, new, "--apply")

        assert User.objects.get(pk=new).username == shadow_reserved_username(new)

    def test_fresh_refuses_in_both_when_news_reserved_name_is_held(self, M, capsys):
        old_pk, new = uuid.uuid4(), uuid.uuid4()
        User.objects.create_user(pk=old_pk, username=shadow_reserved_username(old_pk))
        _user(shadow_reserved_username(new))

        out = _out(capsys, old_pk, new)
        assert "--apply refuses: OLD's username has the reserved shape" in out
        with pytest.raises(CommandError, match="reserved name"):
            _run(old_pk, new, "--apply")
        assert User.objects.filter(pk=old_pk).exists() and not User.objects.filter(pk=new).exists()

    def test_an_ordinary_username_is_still_taken_from_old(self, M):
        old = _user("plain_old")
        new = _user(shadow_reserved_username(uuid.uuid4()))
        _run(old.pk, new.pk, "--apply", "--merge-into-existing")
        assert User.objects.get(pk=new.pk).username == "plain_old"


@pytest.mark.django_db
class TestTheParkingName:
    """F6."""

    def test_a_row_named_after_the_new_id_does_not_block(self, M):
        old, new = _user(), uuid.uuid4()
        _user(f"rekey_{new.hex}")
        _run(old.pk, new, "--apply")
        assert User.objects.get(pk=new).username == old.username

    def test_a_collision_is_retried_once_with_a_new_name(self, M):
        old, new = _user(), uuid.uuid4()
        taken, fresh = uuid.uuid4(), uuid.uuid4()
        _user(f"rekey_{taken.hex}")
        # dry-run part, first INSERT (collides), retry
        with mock.patch.object(command, "uuid4", side_effect=[taken, taken, fresh]):
            _run(old.pk, new, "--apply")
        assert User.objects.get(pk=new).username == old.username

    def test_two_collisions_refuse_and_change_nothing(self, M):
        old, new = _user(), uuid.uuid4()
        taken = uuid.uuid4()
        _user(f"rekey_{taken.hex}")
        with mock.patch.object(command, "uuid4", return_value=taken), \
                pytest.raises(CommandError, match="nothing was changed"):
            _run(old.pk, new, "--apply")
        assert User.objects.filter(pk=old.pk).exists() and not User.objects.filter(pk=new).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("clean_registry")
class TestAFailingRepointer:
    """F7."""

    @pytest.mark.parametrize("apply", [False, True])
    def test_count_raising_is_a_clean_refusal(self, M, apply):
        old = _user()
        rekey.register_user_repointer("broken_count",
                                      count=mock.Mock(side_effect=KeyError("x")),
                                      repoint=lambda o, n, u: 0)
        args = [old.pk, uuid.uuid4()] + (["--apply"] if apply else [])
        with pytest.raises(CommandError, match="'broken_count' failed to count"):
            _run(*args)
        assert User.objects.filter(pk=old.pk).exists()

    def test_repoint_raising_names_it_and_changes_nothing(self, M):
        old, new = _user(), uuid.uuid4()
        M["HardRevDoc"].objects.create(owner=old)
        rekey.register_user_repointer("broken_move", count=lambda o, u: 1,
                                      repoint=mock.Mock(side_effect=ValueError("x")))
        with pytest.raises(CommandError, match="'broken_move' failed"):
            _run(old.pk, new, "--apply")
        assert M["HardRevDoc"].objects.filter(owner_id=old.pk).count() == 1
        assert not User.objects.filter(pk=new).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("clean_registry")
class TestACharColumnMatchesBothForms:
    """F12."""

    def test_count_and_move_keep_each_rows_form(self, M, capsys):
        Ref = M["HardCharRef"]
        rekey.register_user_id_column(Ref, "actor_ref")
        old, new = _user(), uuid.uuid4()
        dashed = Ref.objects.create(actor_ref=str(old.pk))
        hexed = Ref.objects.create(actor_ref=old.pk.hex)
        other = Ref.objects.create(actor_ref=str(uuid.uuid4()))

        assert "  users.HardCharRef.actor_ref: 2" in _out(capsys, old.pk, new)
        _run(old.pk, new, "--apply")

        assert Ref.objects.get(pk=dashed.pk).actor_ref == str(new)
        assert Ref.objects.get(pk=hexed.pk).actor_ref == new.hex
        assert Ref.objects.get(pk=other.pk).actor_ref == other.actor_ref


FLAGS = ["--carry-privileges", "--keep-inactive", "--activate", "--force-lifecycle",
         "--merge-into-existing"]


def _old(active):
    old = _user(email=f"{uuid.uuid4().hex[:6]}@corp.example", password="Pw12345!x",
                is_staff=True, is_superuser=True, staff_roles=["support"], is_active=active)
    old.groups.add(Group.objects.get_or_create(name="Staff")[0])
    old.user_permissions.add(Permission.objects.get(codename="view_user"))
    return old


@pytest.mark.django_db
class TestTheDryRunIsTheApply:
    """F8 a/b, and the general rule: what --apply refuses for a reason known
    in advance, the dry run reports; what it stores, the dry run printed."""

    def test_merge_carry_prints_the_real_permission_count(self, M, capsys):
        old = _old(True)
        new = _user()
        new.user_permissions.add(Permission.objects.get(codename="view_user"))
        out = _out(capsys, old.pk, new.pk, "--merge-into-existing", "--carry-privileges")
        assert _table(out)["permissions"][3] == "1"
        _run(old.pk, new.pk, "--apply", "--merge-into-existing", "--carry-privileges")
        assert User.objects.get(pk=new.pk).user_permissions.count() == 1

    def test_the_matrix(self, M, capsys):
        mismatches = []
        for fresh, active in itertools.product((True, False), (True, False)):
            for n in range(len(FLAGS) + 1):
                for combo in itertools.combinations(FLAGS, n):
                    old = _old(active)
                    if fresh:
                        new_pk = uuid.uuid4()
                    else:
                        new_row = _user(shadow_reserved_username(uuid.uuid4()))
                        new_row.groups.add(Group.objects.get_or_create(name="NewG")[0])
                        new_row.user_permissions.add(Permission.objects.get(codename="view_user"))
                        new_pk = new_row.pk
                    dry, dry_error = _try(capsys, old.pk, new_pk, *combo)
                    _, apply_error = _try(capsys, old.pk, new_pk, "--apply", *combo)
                    case = ("fresh" if fresh else "merge", active, combo)
                    if apply_error:
                        if dry_error is None and "--apply refuses:" not in dry:
                            mismatches.append(("apply refused, dry run silent", case, apply_error))
                        if not User.objects.filter(pk=old.pk).exists():
                            mismatches.append(("refused but changed", case))
                        continue
                    if "--apply refuses:" in dry:
                        mismatches.append(("dry run refused, apply moved", case))
                    stored = command._snapshot(User.objects.get(pk=new_pk))
                    for column, parts in _table(dry).items():
                        if parts[3] != command._shown(column, stored[column]):
                            mismatches.append(("after", case, column, parts[3], stored[column]))
        assert mismatches == []

    @requires_postgres
    def test_a_unique_index_with_include_columns(self, M, capsys):
        with connection.cursor() as cursor:
            cursor.execute('CREATE UNIQUE INDEX hard_include ON "users" (first_name) '
                           "INCLUDE (email)")
        old, new = _user(first_name="Ixy", email="ixy@example.com"), uuid.uuid4()
        dry, dry_error = _try(capsys, old.pk, new)
        _, apply_error = _try(capsys, old.pk, new, "--apply")
        assert (dry_error, "--apply refuses" in dry, apply_error) == (None, False, None)
        assert User.objects.get(pk=new).first_name == "Ixy"


class _Deadlock(Exception):
    pgcode = sqlstate = "40P01"


@pytest.mark.django_db
class TestARetryableFailure:
    """F8 c."""

    def test_a_deadlock_says_a_rerun_is_safe(self, M):
        old, new = _user(), uuid.uuid4()
        M["HardRevDoc"].objects.create(owner=old)
        error = OperationalError("deadlock detected")
        error.__cause__ = _Deadlock()
        with mock.patch.object(command, "move_rows", side_effect=error), \
                pytest.raises(CommandError, match="deadlock.*safe to re-run"):
            _run(old.pk, new, "--apply")
        assert User.objects.filter(pk=old.pk).exists() and not User.objects.filter(pk=new).exists()

    @pytest.mark.parametrize("value", ["0", "-1", "nan"])
    def test_a_bad_lock_timeout_is_refused(self, M, value):
        with pytest.raises(CommandError, match="--lock-timeout"):
            _run(_user().pk, uuid.uuid4(), "--lock-timeout", value)


def _in_thread(fn):
    result = {}

    def run():
        try:
            result["value"] = fn()
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            connections.close_all()

    thread = threading.Thread(target=run)
    thread.start()
    return thread, result


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_a_held_row_lock_times_out_cleanly(M):
    old, new = _user(), uuid.uuid4()
    holding, release = threading.Event(), threading.Event()

    def hold():
        with transaction.atomic():
            list(User.objects.select_for_update().filter(pk=old.pk))
            holding.set()
            release.wait(30)

    thread, _ = _in_thread(hold)
    assert holding.wait(10)
    started = time.monotonic()
    try:
        with pytest.raises(CommandError, match="lock timeout.*safe to re-run"):
            _run(old.pk, new, "--apply", "--lock-timeout", "0.5")
    finally:
        release.set()
        thread.join(30)
    assert time.monotonic() - started < 5
    assert User.objects.filter(pk=old.pk).exists() and not User.objects.filter(pk=new).exists()


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_a_real_deadlock_is_all_or_nothing(M):
    """A request holds a moved row and then waits for OLD's user row while
    the command holds OLD and waits for that row. PostgreSQL kills one of
    them; whichever it is, nothing is half-done, and a refused command says
    a re-run is safe."""
    Doc = M["HardRevDoc"]
    old, new = _user(), uuid.uuid4()
    doc = Doc.objects.create(owner=old)
    holding = threading.Event()

    def request():
        with transaction.atomic():
            Doc.objects.filter(pk=doc.pk).update(deleted=False)
            holding.set()
            time.sleep(1.0)
            User.objects.filter(pk=old.pk).update(first_name="req")
        return "committed"

    thread, result = _in_thread(request)
    assert holding.wait(10)
    try:
        _run(old.pk, new, "--apply")
        outcome = "moved"
    except CommandError as exc:
        outcome = str(exc)
    thread.join(30)
    if outcome == "moved":
        assert not User.objects.filter(pk=old.pk).exists()
        assert str(Doc.objects.get(pk=doc.pk).owner_id) == str(new)
    else:
        assert "safe to re-run" in outcome, outcome
        assert result.get("value") == "committed", result
        assert User.objects.filter(pk=old.pk).exists() and not User.objects.filter(pk=new).exists()
        assert str(Doc.objects.get(pk=doc.pk).owner_id) == str(old.pk)
