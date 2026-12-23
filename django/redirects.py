"""Where a view may send the browser when the caller named the destination.

A ``next``, ``return_to`` or ``redirect_after`` value comes from the request.
Pass it through :func:`safe_redirect_path` before it reaches a ``Location``
header, a link or a stored return URL::

    from stapel_core.django.redirects import safe_redirect_path

    target = safe_redirect_path(
        request.GET.get("next"), default=admin_index_url(), request=request
    )
    return HttpResponseRedirect(target)

Use ``HttpResponseRedirect``, not ``django.shortcuts.redirect``: the shortcut
also reads its argument as a URL name.

The host half of the decision is Django's ``url_has_allowed_host_and_scheme``
and the site registry (``STAPEL_SITES``); this module adds one strict reading
of the value itself. A value is returned exactly as it was given or not at
all: nothing is trimmed, decoded or rewritten on the way out.
"""
from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from urllib.parse import unquote, urlsplit

from django.utils.encoding import iri_to_uri
from django.utils.http import url_has_allowed_host_and_scheme

__all__ = ["is_safe_redirect_target", "safe_redirect_path"]

#: Longest accepted value in characters (Django's own limit for a URL it
#: compares with allowed hosts), and in bytes once it is a ``Location`` header.
_MAX_LENGTH = 2048
_MAX_ENCODED_LENGTH = 8192


def _is_plain_text(value: str) -> bool:
    """No backslash, control character or lone surrogate."""
    return "\\" not in value and not any(
        unicodedata.category(char) in ("Cc", "Cs") for char in value
    )


def _is_plain_path(path: str) -> bool:
    """Is *path* unambiguous, both as written and percent-decoded once?

    Decoded exactly once, and only to look at it. A path that is still encoded
    after that is refused rather than decoded again.
    """
    try:
        decoded = unquote(path, errors="strict")
        if unquote(decoded, errors="strict") != decoded:
            return False
    except UnicodeDecodeError:
        return False
    return (
        not decoded.startswith("//")
        and _is_plain_text(decoded)
        and not {".", ".."} & set(decoded.split("/"))
    )


def is_safe_redirect_target(
    candidate: object,
    *,
    request=None,
    allowed_hosts: str | Iterable[str] | None = None,
) -> bool:
    """May this deployment redirect to *candidate*?

    ``True`` for a path that starts with a single ``/``, and for an absolute
    ``http(s)`` URL whose host is

    * the host of *request*, or one of *allowed_hosts* (exact ``host[:port]``,
      no wildcards) — ``https`` only when *request* is secure or not given;
    * a host or alias in ``STAPEL_SITES`` — ``https`` on the default port only.

    Anything else is ``False``, including a value that is not a ``str``. Never
    raises on account of *candidate*. The full rules are in MODULE.md,
    "Redirect targets".
    """
    if not isinstance(candidate, str) or not 0 < len(candidate) <= _MAX_LENGTH:
        return False
    if candidate != candidate.strip() or not _is_plain_text(candidate):
        return False
    if candidate.startswith("//") or len(iri_to_uri(candidate)) > _MAX_ENCODED_LENGTH:
        return False
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return False
    if not _is_plain_path(parts.path):
        return False
    if candidate.startswith("/"):
        return True
    if not parts.scheme or not parts.netloc or "@" in parts.netloc:
        return False

    from stapel_core.django.sites.helpers import request_host, site_registry

    if isinstance(allowed_hosts, str):
        allowed_hosts = (allowed_hosts,)
    hosts = {host for host in (request_host(request), *(allowed_hosts or ())) if host}
    return url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts=hosts,
        require_https=request is None or request.is_secure(),
    ) or site_registry().is_site_origin(candidate)


def safe_redirect_path(
    candidate: object,
    *,
    default: str,
    request=None,
    allowed_hosts: str | Iterable[str] | None = None,
) -> str:
    """*candidate* when :func:`is_safe_redirect_target` accepts it, else *default*.

    *default* is returned as given and is not validated: it is the calling
    code's own destination, never another value from the request.
    """
    if is_safe_redirect_target(
        candidate, request=request, allowed_hosts=allowed_hosts
    ):
        return candidate  # type: ignore[return-value]  # a str, checked above
    return default
