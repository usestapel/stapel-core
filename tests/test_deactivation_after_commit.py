"""Creating a user never touches the revocation store: no record is lifted."""
import uuid
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import override_settings

from stapel_core.core.revocation_store import reset_revocation_cache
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


def test_an_explicit_deactivation_in_the_sign_up_transaction_stays():
    """The row stays active; the record is the only thing that refuses it."""
    with transaction.atomic():
        user = create()
        assert deactivate_user(user.pk)
    assert user.is_active is True
    assert is_user_deactivated(user.pk) is True


def test_an_explicit_deactivation_after_the_sign_up_stays():
    user = create()
    deactivate_user(user.pk)
    assert is_user_deactivated(user.pk) is True


def test_a_recreated_id_stays_refused_until_it_is_saved_active():
    uid = uuid.uuid4()
    deactivate_user(uid)
    user = create(pk=uid)
    assert is_user_deactivated(uid) is True
    user.save()
    assert is_user_deactivated(uid) is False


def test_deactivated_before_the_commit_stays_deactivated():
    with transaction.atomic():
        user = create()
        user.is_active = False
        user.save()
        assert is_user_deactivated(user.pk) is True  # at once, not after commit
    assert is_user_deactivated(user.pk) is True


def test_a_store_that_is_down_does_not_fail_a_sign_up():
    with patch(
        "stapel_core.core.revocation_store.revocation_cache", side_effect=ConnectionError
    ):
        user = create()
    assert get_user_model().objects.filter(pk=user.pk).exists()
