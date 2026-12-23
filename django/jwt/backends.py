"""
Django authentication backend for JWT authentication.

This backend allows Django to authenticate users via JWT tokens.
"""

import logging
from django.contrib.auth.backends import BaseBackend
from django.contrib.auth import get_user_model

from .guard import session_backend_user
from .provider import jwt_provider
from .utils import get_or_create_user_from_jwt

logger = logging.getLogger(__name__)

User = get_user_model()


class JWTAuthBackend(BaseBackend):
    """
    Django authentication backend for JWT tokens.

    Authentication is delegated to the shared ``jwt_provider`` singleton so the
    JWT config, token manager and blacklist are initialised exactly once.

    The credential this backend verifies is the token's signature, checked by
    ``jwt_provider.validate_token``; it authenticates on the ``jwt_token``
    keyword alone and returns ``None`` for a username/password call, so it can
    never admit anyone on an unverified secret. ``verifies_credentials`` states
    that out loud for the ``stapel_auth_backends`` boot gate — without it, a
    project that wires this backend (a client fleet does) refuses to start.
    """

    #: See the class docstring: this backend checks a real credential.
    verifies_credentials = True

    def authenticate(self, request, jwt_token=None, **kwargs):
        """
        Authenticate user using JWT token.

        Args:
            request: Django HttpRequest instance
            jwt_token: JWT token string
            **kwargs: Additional arguments

        Returns:
            User instance if authentication successful, None otherwise
        """
        if not jwt_token:
            return None

        try:
            user_data = jwt_provider.validate_token(jwt_token)
            if not user_data:
                logger.debug("Invalid JWT token")
                return None

            user = get_or_create_user_from_jwt(user_data)
            if not user:
                logger.error("Failed to get/create user from JWT")
                return None
            return user

        except Exception as e:
            logger.error(f"Error in JWTAuthBackend: {e}", exc_info=True)
            return None

    def get_user(self, user_id):
        """
        Get user by ID.

        Required by Django authentication system: this is what resolves
        ``request.user`` from the session on every request AFTER the one that
        authenticated. It therefore has to re-apply the account-lifecycle
        gate — ``ModelBackend.get_user`` does (``user_can_authenticate``), and
        an override that quietly drops it lets a deactivated account keep a
        live session until the session cookie itself expires. The rest of the
        guard applies as well (``guard.session_backend_user``).

        Args:
            user_id: User primary key

        Returns:
            User instance, or None if unknown or not active
        """
        try:
            user = User.objects.get(pk=user_id)
        except User.DoesNotExist:
            return None
        if not getattr(user, "is_active", True):
            logger.debug("Session user %r is not active; resolving to None", user_id)
            return None
        return session_backend_user(user)
