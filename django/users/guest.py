"""Is this account a guest, and does this service know?

``is_anonymous`` cannot say "nobody told us": it is a boolean and its default
is ``False``. A copy of an account is often created by an event that carries
only an id, so the column then reads "registered" for a guest. The answer that
includes "not known yet" is :func:`guest_status`.

No column was added for it. ``auth_type`` is empty on a copy created without
the flag (:data:`AUTH_TYPE_UNKNOWN`): the issuer never sends an empty one, so
the first token or event that states the flag also fills it.
"""

from __future__ import annotations

import uuid
from typing import Any, Mapping, Optional

#: ``auth_type`` of a guest account.
AUTH_TYPE_GUEST = "anonymous"

#: ``auth_type`` of a copy whose issuer has not said what the account is.
AUTH_TYPE_UNKNOWN = ""


def stated_guest(claims: Mapping[str, Any]) -> Optional[bool]:
    """What *claims* (a token's or an event's) say: guest, registered, or
    ``None`` for neither. The flag decides; without it ``auth_type`` does. A
    key with no value says nothing, and neither does ``False`` next to an
    empty ``auth_type``: that is the two columns of an unknown copy, passed on
    by a service that read them raw."""
    flag = claims.get("is_anonymous")
    auth_type = claims.get("auth_type")
    if flag or (flag is not None and auth_type != AUTH_TYPE_UNKNOWN):
        return bool(flag)
    if auth_type:
        return auth_type == AUTH_TYPE_GUEST
    return None


def legacy_default_username(pk) -> str:
    """The name ``ensure_shadow_user`` gave a copy before 0.107.5 when the
    event had none: ``user_`` and the first 12 hex digits of its own id."""
    try:
        suffix = uuid.UUID(str(pk)).hex[:12]
    except ValueError:
        suffix = str(pk)[:12]
    return f"user_{suffix}"


def guest_status(user) -> Optional[bool]:
    """``True`` for a guest, ``False`` for a registered account, ``None`` when
    this service has not been told. Reads the instance only, no query.

    For a limit (money, quota, access) treat ``None`` as a guest::

        limited = guest_status(user) is not False

    A request that carries a token syncs the copy before the view runs, so a
    registered person is not limited there. ``None`` is what a background job
    or an event handler meets before the account's first token or
    ``user.created`` / ``user.updated`` event.

    A copy created by core before 0.107.5 has the model defaults instead of
    the empty ``auth_type``. It is recognised, and is ``None``, while it holds
    nothing but them: the default username of its own id, ``auth_type`` email,
    no email and no phone. Such a copy that was created with an email or a
    username but without the flag cannot be recognised and reads ``False``.
    """
    if user is None or getattr(user, "is_anonymous", False):
        return True
    auth_type = getattr(user, "auth_type", None)
    if auth_type == AUTH_TYPE_UNKNOWN:
        return None
    if (
        auth_type == "email"
        and not getattr(user, "email", None)
        and not getattr(user, "phone", None)
        and getattr(user, "username", None) == legacy_default_username(user.pk)
    ):
        return None
    return False


__all__ = [
    "AUTH_TYPE_GUEST",
    "AUTH_TYPE_UNKNOWN",
    "guest_status",
    "legacy_default_username",
    "stated_guest",
]
