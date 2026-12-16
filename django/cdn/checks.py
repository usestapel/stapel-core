"""System checks for ``stapel_core.django.cdn`` (tag ``stapel_cdn``).

E-level — declaring ``CdnImageField``/``CdnImageListField`` is cheap; two
things are easy to get wrong and previously failed only deep in production,
per-request, instead of at ``manage.py check`` / boot-smoke time
(cdn-modularity.md §0.1, the "half the stack is modular, half isn't, and
nothing catches the mismatch" finding):

* **E001** — the field's ``image_type`` is not in this deployment's
  ``STAPEL_CDN["ASSET_TYPES"]``. Before 0.12.4 this either raised
  ``ValueError`` at class-definition time against a frozen 6-value enum
  (the legacy marketplace behavior — impossible for a host project to add
  its own type) or, after the freeze was lifted, would only surface as a
  ``ValidationError`` inside ``full_clean()`` — a path plenty of DRF
  viewsets skip.
* **E003/E004/E005** — the claim mechanism (``claims.py``): a media-named
  column outside the ``CdnRef*`` type, a claim-key collision, a broken
  ``cdn_claim``. Non-silenceable (``check_guard``).
* **E002** — *any* CDN field is declared at all, but ``cdn.media_exists``
  is not reachable over this deployment's comm transport — i.e. the cdn
  module/service was never wired up. This is the literal client incident
  (cdn-modularity.md §0.5): a model field frozen to CDN format with no CDN
  service behind it, caught only when a user clicks "Change avatar" in
  production.

  What "reachable" means is the transport's answer, not the route table's:
  ``FUNCTION_ROUTES`` is http-only, so reading it under NATS (where the
  subject IS the function name) reported a correctly wired fleet as unwired.
  ``comm.function_unreachable_reason`` asks each transport the question it
  can actually answer.
"""
from __future__ import annotations

from django.core import checks

from stapel_core.django.check_guard import (
    SecurityCriticalError,
    SecurityCriticalWarning,
    declare_security_critical,
)

E001_TYPE_NOT_CONFIGURED = "stapel_core.cdn.E001"
E002_CDN_ROUTE_MISSING = "stapel_core.cdn.E002"

# E003-E005 guard the claim mechanism (stapel_core.django.cdn.claims). A
# silenced one is media destroyed by the CDN's collector two days later, so
# SILENCED_SYSTEM_CHECKS does not apply; a deployment that really needs an
# exception states it per check, with a reason, in
# STAPEL_SECURITY_CHECK_WAIVERS — or exempts the field (CDN_EXEMPT_FIELDS).
E003_UNSANCTIONED_MEDIA_FIELD = declare_security_critical(
    "stapel_core.cdn.E003",
    "a media field outside the CdnRef* type holds refs nobody claims; the CDN destroys them",
)
E004_CLAIM_IDENTITY_COLLISION = declare_security_critical(
    "stapel_core.cdn.E004",
    "two models publish claims under one key; one releases the other's media",
)
E005_BROKEN_CLAIM = declare_security_critical(
    "stapel_core.cdn.E005",
    "a claim declaration that cannot be evaluated claims nothing",
)
E006_SAVE_BASE_PATCHED = declare_security_critical(
    "stapel_core.cdn.E006",
    "Model.save_base was replaced; the claim guard can no longer tell a tracked save from an untracked write",
)

CDN_MEDIA_EXISTS = "cdn.media_exists"


def _iter_cdn_fields():
    from django.apps import apps

    from .fields import CdnImageField, CdnImageListField

    for model in apps.get_models():
        for field in model._meta.get_fields():
            if isinstance(field, (CdnImageField, CdnImageListField)):
                yield model, field


@checks.register("stapel_cdn")
def check_cdn_field_types_configured(app_configs=None, **kwargs):
    """E001 — a declared ``image_type`` is missing from ``ASSET_TYPES``."""
    from .conf import cdn_settings

    allowed = set(cdn_settings.ASSET_TYPES)
    findings = []
    for model, field in _iter_cdn_fields():
        if field.image_type in allowed:
            continue
        findings.append(
            checks.Error(
                f"{model._meta.label}.{field.name}: CdnImageField(image_type="
                f"{field.image_type!r}) is declared, but {field.image_type!r} "
                f"is missing from STAPEL_CDN['ASSET_TYPES'] ({sorted(allowed)}) "
                "— validate()/full_clean() will fail on every attempt to "
                "save a non-empty value for this field.",
                hint="Add the type to this project's STAPEL_CDN['ASSET_TYPES'] "
                     "(default ('avatar',)) or change the field's image_type.",
                id=E001_TYPE_NOT_CONFIGURED,
                obj=field,
            )
        )
    return findings


@checks.register("stapel_cdn")
def check_cdn_module_wired(app_configs=None, **kwargs):
    """E002 — CDN fields exist, but ``cdn.media_exists`` is unreachable."""
    fields = list(_iter_cdn_fields())
    if not fields:
        return []

    from stapel_core.comm.functions import function_unreachable_reason

    reason = function_unreachable_reason(CDN_MEDIA_EXISTS)
    if reason is None:
        return []
    labels = sorted({f"{model._meta.label}.{field.name}" for model, field in fields})
    return [
        checks.Error(
            "CdnImageField/CdnImageListField are declared (" + ", ".join(labels) +
            f"), but {CDN_MEDIA_EXISTS} is not reachable in this deployment "
            f"({reason}) — the cdn module is not wired up, and any "
            "check/upload through these fields will fail at runtime on every "
            "attempt.",
            hint="Wire up stapel-cdn for the transport this deployment runs — "
                 "install it in this process (inprocess), add a "
                 "STAPEL_COMM['FUNCTION_ROUTES'] entry for 'cdn.' (http), or "
                 "run the cdn service's `manage.py serve_functions` (nats) — "
                 "or remove CdnImageField from the project's models in favor "
                 "of a source without CDN (e.g. stapel_core.media / a "
                 "separate source field).",
            id=E002_CDN_ROUTE_MISSING,
        )
    ]


def _concrete_models(models=None):
    from django.apps import apps

    for model in (models if models is not None else apps.get_models()):
        meta = model._meta
        if meta.abstract or meta.proxy or meta.swapped:
            continue
        yield model


def _is_text_column(f) -> bool:
    from django.db import models as m

    if isinstance(f, m.URLField):
        return False
    if isinstance(f, (m.CharField, m.TextField, m.JSONField)):
        return True
    return type(f).__name__ == "ArrayField"


def unsanctioned_media_fields(models=None) -> list[tuple]:
    """``(model, field, reason_problem)`` for every E003 finding."""
    from .claims import MEDIA_FIELD_NAMES, exempt_fields

    out = []
    for model in _concrete_models(models):
        exempt = exempt_fields(model)
        for f in model._meta.local_concrete_fields:
            if f.name not in MEDIA_FIELD_NAMES or getattr(f, "_cdn_holds_refs", False):
                continue
            if not _is_text_column(f):
                continue
            reason = exempt.get(f.name)
            if isinstance(reason, str) and reason.strip():
                continue
            out.append((model, f, f.name in exempt))
    return out


def e003_level() -> str:
    from .conf import claims_settings

    level = str(claims_settings.E003_LEVEL or "warn").strip().lower()
    return "error" if level == "error" else "warn"


@checks.register("stapel_cdn")
def check_media_fields_use_ref_type(app_configs=None, models=None, **kwargs):
    """E003 — a media-named text/JSON column that is not a ``CdnRef*`` field.

    Severity from ``STAPEL_CDN_CLAIMS["E003_LEVEL"]`` (``"warn"`` default in
    this release, ``"error"`` after the holder libraries adopt the type);
    non-silenceable at either level.
    """
    message_class = SecurityCriticalError if e003_level() == "error" else SecurityCriticalWarning
    findings = []
    for model, f, empty_reason in unsanctioned_media_fields(models):
        label = f"{model._meta.label}.{f.name}"
        detail = (
            f" Its {model.__name__}.CDN_EXEMPT_FIELDS entry has no reason, and "
            "an exemption without a reason is not one."
            if empty_reason else ""
        )
        findings.append(message_class(
            f"{label} is a {type(f).__name__} named like media, and not a "
            "CdnRefField/CdnRefListField. A CDN ref stored there is never "
            "claimed, and the CDN destroys unclaimed media after its TTL "
            "(UNCLAIMED_TTL_HOURS, 48 h by default)." + detail,
            hint=(
                "Declare it as stapel_core.django.cdn.CdnRefField (one ref) or "
                "CdnRefListField (a list; item_key= for dict items): the field "
                "claims its refs on every write path. If it holds something "
                f"else, say so on the model: CDN_EXEMPT_FIELDS = {{{f.name!r}: "
                "'what it holds instead'}} — or, for a model this project "
                "cannot edit, STAPEL_CDN_CLAIMS['EXEMPT_FIELDS'] = "
                f"{{{(model._meta.label + '.' + f.name)!r}: 'reason'}}."
            ),
            obj=f,
            id=E003_UNSANCTIONED_MEDIA_FIELD,
        ))
    return findings


W001_CLAIMS_SYNC_NOT_SCHEDULED = "stapel_core.cdn.W001"


def _claims_sync_scheduled(schedule) -> tuple[bool, bool]:
    """(windowed entry present, full-scan entry present), matched by task name."""
    from .tasks import CLAIMS_SYNC_TASK_NAME

    windowed = full = False
    for entry in schedule.values():
        if not isinstance(entry, dict) or entry.get("task") != CLAIMS_SYNC_TASK_NAME:
            continue
        if (entry.get("kwargs") or {}).get("since"):
            windowed = True
        else:
            full = True
    return windowed, full


@checks.register("stapel_cdn")
def check_claims_sync_is_scheduled(app_configs=None, **kwargs):
    """W001 — this process runs beat, claim models exist, the reconcile is not in it.

    Like ``stapel_taskstore.W001``: silent in a process without a beat
    schedule (the reconcile has to run somewhere, not everywhere).
    """
    from django.conf import settings

    from .claims import registered_claims

    schedule = getattr(settings, "CELERY_BEAT_SCHEDULE", None) or {}
    if not schedule or not registered_claims():
        return []
    windowed, full = _claims_sync_scheduled(schedule)
    if windowed and full:
        return []
    missing = [name for name, ok in (("daily --since 72h", windowed), ("weekly full scan", full)) if not ok]
    return [checks.Warning(
        "This process runs a Celery beat schedule and has CDN claim models, but "
        "the claim reconcile is not fully scheduled (missing: " + ", ".join(missing) + ").",
        hint="Add **get_cdn_claims_beat_schedule() from stapel_core.django.cdn.tasks to "
             "CELERY_BEAT_SCHEDULE. The daily entry repairs lost publishes; the weekly "
             "full scan covers writes that do not bump auto_now. Without Celery, run "
             "`manage.py cdn_claims_sync --since 72h` daily and `manage.py "
             "cdn_claims_sync` weekly from cron.",
        id=W001_CLAIMS_SYNC_NOT_SCHEDULED,
    )]


def _claims_of(models=None):
    from .claims import declared_claim, ref_fields_of, resolve_claim

    return [
        resolve_claim(m) for m in _concrete_models(models)
        if ref_fields_of(m) or declared_claim(m) is not None
    ]


@checks.register("stapel_cdn")
def check_claim_identity_unique(app_configs=None, models=None, **kwargs):
    """E004 — two claim models resolve to the same ``(service, entity_type)``."""
    groups: dict = {}
    for claim in _claims_of(models):
        groups.setdefault((claim.service, claim.entity_type), []).append(claim)
    findings = []
    for (service, entity_type), claims in sorted(groups.items()):
        if len(claims) < 2:
            continue
        labels = sorted(c.label for c in claims)
        findings.append(SecurityCriticalError(
            f"{', '.join(labels)} all publish CDN claims under "
            f"'{service}/{entity_type}/<id>'. Two entities with the same id "
            "share one claim key, so releasing one releases the other's media.",
            hint="Give each model its own identity: cdn_claim = CdnClaim("
                 "service=..., entity_type=...). Never rename an identity that "
                 "has claims in production — run cdn_claims_sync after a change.",
            obj=claims[0].model,
            id=E004_CLAIM_IDENTITY_COLLISION,
        ))
    return findings


@checks.register("stapel_cdn")
def check_claim_declarations(app_configs=None, models=None, **kwargs):
    """E005 — a ``cdn_claim`` that names missing fields or non-callables."""
    findings = []
    for claim in _claims_of(models):
        for problem in claim.problems:
            findings.append(SecurityCriticalError(
                f"{claim.label}.cdn_claim: {problem}. The claim cannot be "
                "evaluated as declared.",
                hint="watch / entity_id name concrete fields of the model; "
                     "live / extra_refs / refs_from are module-level callables.",
                obj=claim.model,
                id=E005_BROKEN_CLAIM,
            ))
    return findings


@checks.register("stapel_cdn")
def check_save_base_intact(app_configs=None, **kwargs):
    """E006 — ``Model.save_base`` is no longer the function the guard captured.

    The guard reads the ``save_base`` frame off the stack to tell ``save()``
    from ``QuerySet.update()``; a patched or wrapped ``save_base`` hides that
    frame and every save would then look untracked (or worse, the reverse).
    """
    from django.db.models.base import Model

    from .claims import _SAVE_BASE_CODE

    if Model.save_base.__code__ is _SAVE_BASE_CODE:
        return []
    return [SecurityCriticalError(
        "django.db.models.Model.save_base was replaced after stapel_core's CDN "
        "claims captured it (a monkey-patch, a wrapper or a patched Django). "
        "The untracked-write guard cannot identify saves and cannot be trusted.",
        hint="Remove the patch, or apply it before stapel_core.django.cdn.claims "
             "is imported and keep the original code object.",
        id=E006_SAVE_BASE_PATCHED,
    )]


__all__ = [
    "E006_SAVE_BASE_PATCHED",
    "check_save_base_intact",
    "E003_UNSANCTIONED_MEDIA_FIELD",
    "E004_CLAIM_IDENTITY_COLLISION",
    "E005_BROKEN_CLAIM",
    "W001_CLAIMS_SYNC_NOT_SCHEDULED",
    "check_claims_sync_is_scheduled",
    "e003_level",
    "check_claim_declarations",
    "check_claim_identity_unique",
    "check_media_fields_use_ref_type",
    "unsanctioned_media_fields",
    "CDN_MEDIA_EXISTS",
    "E001_TYPE_NOT_CONFIGURED",
    "E002_CDN_ROUTE_MISSING",
    "check_cdn_field_types_configured",
    "check_cdn_module_wired",
]
