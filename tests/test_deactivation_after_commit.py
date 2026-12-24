"""Creating a user touches the revocation store only after the commit."""
import uuid
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import override_settings

from stapel_core.core.revocation_store import reset_revocation_cache
from stapel_core.django.jwt import deactivation
from stapel_core.django.jwt.deactivation import (
    connect_deactivation_broadcast,
    deactivate_user,
    is_user_deactivated,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def issuer():
    from stapel_core.core.revocation_store import revocation_cache

    reset_revocation_cache()
    revocation_cache().clear()
    connect_deactivation_broadcast()
    with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False):
        yield
    revocation_cache().clear()
    reset_revocation_cache()


def create(**fields):
    return get_user_model().objects.create(username=f"c-{uuid.uuid4().hex[:8]}", **fields)


def test_sign_up_does_not_talk_to_the_store_inside_its_transaction():
    with patch("stapel_core.core.revocation_store.revocation_cache") as store:
        with transaction.atomic():
            create()
            assert store.mock_calls == []


def test_a_recreated_id_is_lifted_after_commit():
    uid = uuid.uuid4()
    deactivate_user(uid)
    with transaction.atomic():
        create(pk=uid)
        assert is_user_deactivated(uid) is True
    assert is_user_deactivated(uid) is False


def test_a_rolled_back_sign_up_lifts_nothing():
    uid = uuid.uuid4()
    deactivate_user(uid)
    with pytest.raises(RuntimeError), transaction.atomic():
        create(pk=uid)
        raise RuntimeError
    assert is_user_deactivated(uid) is True


def test_deactivated_before_the_commit_stays_deactivated():
    with transaction.atomic():
        user = create()
        user.is_active = False
        user.save()
        assert is_user_deactivated(user.pk) is True  # at once, not after commit
    assert is_user_deactivated(user.pk) is True


def test_deactivated_between_the_commit_and_the_lift_stays_deactivated():
    real = deactivation._lift_if_active

    def late(uid, using=None):
        row = get_user_model().objects.get(pk=uid)
        row.is_active = False
        row.save()
        real(uid, using)

    with patch.object(deactivation, "_lift_if_active", late):
        user = create()
    assert is_user_deactivated(user.pk) is True


def test_a_store_that_is_down_does_not_fail_a_committed_sign_up():
    with patch(
        "stapel_core.core.revocation_store.revocation_cache", side_effect=ConnectionError
    ):
        user = create()
    assert get_user_model().objects.filter(pk=user.pk).exists()
