"""``jwt/status/`` calls a token valid only when this service would honour it."""
import json
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory, override_settings

from stapel_core.core.revocation_store import reset_revocation_cache
from stapel_core.django.jwt.provider import jwt_provider
from stapel_core.django.jwt.utils import jwt_cookie_names, serialize_user_to_jwt_data
from stapel_core.django.jwt.views import JWTStatusView

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clean_store():
    from stapel_core.core.revocation_store import revocation_cache

    reset_revocation_cache()
    revocation_cache().clear()
    yield
    revocation_cache().clear()
    reset_revocation_cache()


@pytest.fixture(params=[False, True], ids=["issuer", "consumer"])
def mode(request):
    with override_settings(JWT_CREATE_USERS_FROM_TOKEN=request.param):
        yield request.param


@pytest.fixture
def user():
    return get_user_model().objects.create(
        username=f"s-{uuid.uuid4().hex[:8]}", email=f"{uuid.uuid4().hex[:8]}@example.com"
    )


def status(pair):
    request = RequestFactory().get("/jwt/status/")
    request.COOKIES = dict(zip(jwt_cookie_names(), pair))
    request.user = AnonymousUser()
    response = JWTStatusView.as_view()(request)
    assert response.status_code == 200
    tokens = json.loads(response.content)["tokens"]
    for slot in ("access", "refresh"):
        assert (tokens[f"{slot}_token_exp"] is not None) == tokens[f"{slot}_token_valid"]
    return tokens["access_token_valid"], tokens["refresh_token_valid"]


def pair_of(user):
    return jwt_provider.create_tokens_from_data(serialize_user_to_jwt_data(user))


def test_a_live_account(mode, user):
    assert status(pair_of(user)) == (True, True)


def test_a_deactivated_account(mode, user):
    pair = pair_of(user)
    user.is_active = False
    user.save()
    assert status(pair) == (False, False)


def test_a_banned_account(mode, user):
    from stapel_core.django.jwt.authentication import blacklist_user

    pair = pair_of(user)
    blacklist_user(user.pk)
    assert status(pair) == (False, False)


def test_a_deleted_account(mode, user):
    from stapel_core.django.jwt.tombstone import tombstone_user

    pair = pair_of(user)
    tombstone_user(user.pk)
    user.delete()
    assert status(pair) == (False, False)


def test_a_revoked_token(mode, user):
    access, refresh = pair_of(user)
    jwt_provider.blacklist_token(access)
    assert status((access, refresh)) == (False, True)


def test_an_account_not_seen_yet_and_none_is_created():
    data = {"user_id": str(uuid.uuid4()), "email": "n@example.com", "username": "n",
            "is_staff": False, "is_superuser": False, "is_active": True}
    pair = jwt_provider.create_tokens_from_data(data)
    with override_settings(JWT_CREATE_USERS_FROM_TOKEN=True):
        assert status(pair) == (True, True)
    with override_settings(JWT_CREATE_USERS_FROM_TOKEN=False):
        assert status(pair) == (False, False)
    assert not get_user_model().objects.filter(pk=data["user_id"]).exists()


def test_a_genuine_token_that_names_no_account(mode, user):
    import jwt

    config = jwt_provider.config
    pair = [
        jwt.encode(
            {k: v for k, v in jwt.decode(token, options={"verify_signature": False}).items()
             if k != "user_id"},
            config.get_signing_key(), algorithm=config.algorithm,
        )
        for token in pair_of(user)
    ]
    assert status(pair) == (False, False)
