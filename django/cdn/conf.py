"""Settings for ``stapel_core.django.cdn``, resolved through ``AppSettings``.

Configure via a ``STAPEL_CDN`` dict in Django settings::

    STAPEL_CDN = {
        "ASSET_TYPES": ("avatar", "banner"),
    }

``ASSET_TYPES`` is the single source of truth for which ``image_type``
values ``CdnImageField``/``CdnImageListField`` are allowed to declare in
*this* deployment (cdn-modularity.md §2.1/§5) — a host project without any
CDN service wired at all simply never sets this key and gets the
zero-infrastructure default, ``("avatar",)``: the one type every project
plausibly has (a profile avatar), nothing marketplace-specific
(``product``/``chat``/``review``) baked in by default.

``stapel-cdn`` (the server package) reads the *same* ``STAPEL_CDN``
namespace for parity — a project adds a type once, in one dict, and both
the client-side field validation (here) and the server-side upload/serve
path agree on what's legal.
"""
from __future__ import annotations

from stapel_core.conf import AppSettings

#: Zero-infrastructure default — the one CDN type every project plausibly
#: has (a profile avatar). Marketplace-specific types (product/chat/review)
#: are not baked in; a host project adds them explicitly.
DEFAULT_ASSET_TYPES = ("avatar",)

DEFAULTS = {
    "ASSET_TYPES": DEFAULT_ASSET_TYPES,
}

cdn_settings = AppSettings(
    "STAPEL_CDN",
    defaults=DEFAULTS,
    no_env=("ASSET_TYPES",),
)

#: ``STAPEL_CDN_CLAIMS`` — the claim mechanism of ``CdnRef*`` fields
#: (``stapel_core.django.cdn.claims``). Separate from ``STAPEL_CDN`` because
#: holders without a CDN of their own read it too.
#:
#: ``UNTRACKED_WRITE``: what a ``QuerySet.update()`` / ``bulk_update()`` of a
#: ref field does — ``"error"`` (default; raises ``UntrackedCdnRefWrite``) or
#: ``"warn"`` (logs and writes without a claim).
#: ``EXEMPT_FIELDS``: ``{"app_label.ModelName.field": "reason"}`` for media-named
#: fields of models the project cannot edit (``CDN_EXEMPT_FIELDS`` is the
#: class-attribute form for models it can); read by ``stapel_core.cdn.E003``
#: and ``cdn_claims_audit``.
#: ``E003_LEVEL``: ``"warn"`` (default in this release) or ``"error"`` — the
#: severity of ``stapel_core.cdn.E003``. Staged: a fleet rebuilt on this core
#: before its holder libraries adopt ``CdnRef*`` fields must still boot; the
#: default flips to ``"error"`` once the holders are released. Either level is
#: non-silenceable.
CLAIMS_DEFAULTS = {
    "UNTRACKED_WRITE": "error",
    "E003_LEVEL": "warn",
    "EXEMPT_FIELDS": {},
}

claims_settings = AppSettings(
    "STAPEL_CDN_CLAIMS",
    defaults=CLAIMS_DEFAULTS,
    no_env=("EXEMPT_FIELDS",),
)

__all__ = [
    "CLAIMS_DEFAULTS",
    "claims_settings",
    "cdn_settings",
    "DEFAULTS",
    "DEFAULT_ASSET_TYPES",
]
