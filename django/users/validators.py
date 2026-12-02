"""Username validators for the Stapel user canon.

Org-provisioned logins (Workspaces Org Program, spec C1) are namespaced as
``org_slug/local`` — the workspace slug, ONE literal ``/`` separator, then a
local username. Django's stock ``UnicodeUsernameValidator`` forbids ``/``
entirely, so the Stapel user carries this validator instead: it accepts the
exact stock alphabet (letters, digits, ``@ . + - _``), optionally split by a
single slash. Bare usernames validate exactly as before; a leading, trailing
or doubled slash is rejected (both sides of the separator must themselves be
valid usernames). ``shadow_`` followed by 32 hex digits is reserved for
mirrored rows and refused.
"""
from __future__ import annotations

from django.core import validators
from django.utils.deconstruct import deconstructible
from django.utils.translation import gettext_lazy as _


@deconstructible
class StapelUsernameValidator(validators.RegexValidator):
    """Stock username canon, plus at most one ``/`` as an org-namespace separator."""

    # Each side of the optional slash is the stock UnicodeUsernameValidator
    # alphabet ([\w.@+-]+); "exactly one slash" and "no empty sides" both
    # fall out of the shape <part>(/<part>)?. The lookahead refuses the
    # reserved ``shadow_<32 hex>`` name a mirrored row takes when its own
    # username is held by another row (stapel_core.django.users.shadow), in
    # any letter case, so no account can be registered under it first.
    regex = r"^(?!(?i:shadow_[0-9a-f]{32})\Z)[\w.@+-]+(?:/[\w.@+-]+)?\Z"
    message = _(
        "Enter a valid username. This value may contain only letters, "
        "numbers, and @/./+/-/_ characters, with at most one '/' as an "
        "organization separator."
    )
    flags = 0


__all__ = ["StapelUsernameValidator"]
