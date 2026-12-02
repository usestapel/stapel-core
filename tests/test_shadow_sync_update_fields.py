"""The token sync writes only the columns it changed.

A request reads the row, then syncs its claims onto it. If anything else
wrote the row in between (``manage.py rekey_shadow_user`` merging a stale row
into it, an admin edit, another service's projection), a full-row ``save()``
wrote the request's stale copy of every column back over it. The sync now
saves with ``update_fields`` = the columns it changed (plus the model's
``auto_now`` columns), and does not save when nothing changed.
"""
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from stapel_core.django.jwt.utils import _sync_user_from_jwt, get_or_create_user_from_jwt

User = get_user_model()


def _claims(uid, username, email, **extra):
    claims = {"user_id": str(uid), "username": username, "email": email,
              "is_active": True, "is_staff": False, "is_superuser": False}
    claims.update(extra)
    return claims


def _updates(ctx):
    return [q["sql"] for q in ctx.captured_queries
            if q["sql"].lstrip().upper().startswith("UPDATE") and '"users"' in q["sql"]]


@pytest.fixture(params=[True, False], ids=["consumer", "issuer"])
def mode(request):
    with override_settings(JWT_CREATE_USERS_FROM_TOKEN=request.param):
        yield request.param


@pytest.mark.django_db
class TestAStaleInstance:
    def test_a_merge_between_read_and_sync_survives(self, mode):
        uid = uuid.uuid4()
        User.objects.create_user(pk=uid, username=f"shadow_{uid.hex}", email="me@example.com")
        stale = User.objects.get(pk=uid)
        # What a merge writes while the request is in flight.
        User.objects.filter(pk=uid).update(username="restored", first_name="Ada")

        _sync_user_from_jwt(stale, _claims(uid, "restored", "changed@example.com"))

        row = User.objects.get(pk=uid)
        assert (row.username, row.first_name, row.email) == (
            "restored", "Ada", "changed@example.com")

    def test_the_collision_fallback_too(self):
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=True):
            with connection.cursor() as cur:
                cur.execute('CREATE UNIQUE INDEX users_email_uniq_s ON "users" (email)')
            User.objects.create_user(pk=uuid.uuid4(), username="h", email="held@example.com")
            uid = uuid.uuid4()
            User.objects.create_user(pk=uid, username=f"shadow_{uid.hex}",
                                     email="me@example.com", is_staff=True)
            stale = User.objects.get(pk=uid)
            User.objects.filter(pk=uid).update(username="restored", first_name="Ada")

            _sync_user_from_jwt(stale, _claims(uid, "restored", "held@example.com"))

            row = User.objects.get(pk=uid)
            assert (row.username, row.first_name, row.email) == ("restored", "Ada", "me@example.com")
            assert row.is_staff is False


@pytest.mark.django_db
class TestWhatTheSyncWrites:
    def test_nothing_changed_is_no_write(self, mode):
        uid = uuid.uuid4()
        User.objects.create_user(pk=uid, username="u", email="u@example.com")
        with CaptureQueriesContext(connection) as ctx:
            get_or_create_user_from_jwt(_claims(uid, "u", "u@example.com"))
        assert _updates(ctx) == []

    def test_a_change_writes_that_column_and_updated_at_only(self, mode):
        uid = uuid.uuid4()
        User.objects.create_user(pk=uid, username="u", email="u@example.com")
        before = User.objects.get(pk=uid).updated_at
        with CaptureQueriesContext(connection) as ctx:
            get_or_create_user_from_jwt(_claims(uid, "u", "new@example.com"))
        updates = _updates(ctx)
        assert len(updates) == 1
        assert '"email"' in updates[0] and '"updated_at"' in updates[0]
        for column in ('"username"', '"password"', '"first_name"', '"is_active"', '"date_joined"'):
            assert column not in updates[0], column
        assert User.objects.get(pk=uid).updated_at > before

    def test_a_demotion_writes_the_flags(self):
        with override_settings(JWT_CREATE_USERS_FROM_TOKEN=True):
            uid = uuid.uuid4()
            User.objects.create_user(pk=uid, username="s", email="s@example.com",
                                     is_staff=True, is_superuser=True, staff_roles=["support"])
            get_or_create_user_from_jwt(_claims(uid, "s", "s@example.com", staff_roles=[]))
            row = User.objects.get(pk=uid)
            assert (row.is_staff, row.is_superuser, list(row.staff_roles)) == (False, False, [])
