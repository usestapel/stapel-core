"""CDN claims by construction.

stapel-cdn is a reference counter with a collector: an upload nobody claims is
destroyed ``UNCLAIMED_TTL_HOURS`` after it became unreferenced. A model that
stores a ref must therefore claim it, and that used to be a call every module
wrote by hand — and forgot on some write path, which the collector turned
into data loss two days later.

Here the claim belongs to the field type. Every ``CdnRefField`` /
``CdnRefListField`` (and the typed ``CdnImage*`` subclasses) of a model forms
ONE claim per entity — the union of the refs its fields hold, plus
``extra_refs`` — published under ``<service>/<entity_type>/<entity_id>``
(``stapel_core.django.cdn.ref_sync.sync_cdn_refs``). Defaults: app label,
model name, pk. A model overrides them with a class attribute::

    class Post(models.Model):
        images = CdnRefListField(blank=True)
        cover = CdnRefField(blank=True, default="")

        cdn_claim = CdnClaim(
            service="posts", entity_type="post",
            live=lambda post: post.status != "deleted",
            watch=("status",),
            proof="tests/test_cdn_claims.py::test_post_media_survives_sweep",
        )

Write paths:

* ``save()`` (and everything that ends in it): ``pre_save`` reads the STORED
  claim (one query, only when the save can touch a ref/``watch`` field and
  the row may exist); ``post_save`` publishes the diff on commit.
* delete (instance, queryset, cascade): ``post_delete`` releases on commit.
* ``bulk_create``: no signals, but ``Field.pre_save`` runs — an additive claim
  is published on commit.
* ``QuerySet.update(ref=…)`` / ``bulk_update(…, [ref])``: no ``pre_save``, so
  the write is untracked and raises :class:`UntrackedCdnRefWrite`
  (``STAPEL_CDN_CLAIMS["UNTRACKED_WRITE"]``: ``"error"`` default, or
  ``"warn"``). The sanctioned forms are :func:`update` and :func:`bulk_update`.
* ``F()`` / raw SQL / another process: not seen at runtime; ``manage.py
  cdn_claims_sync`` (additive, idempotent) re-asserts claims and
  ``cdn_claims_audit`` reports refs held outside a claim.

A publish never fails the write: a failure is logged by ``sync_cdn_refs`` and
counted here (``cdn_claim_publish_failures_total``); the reconcile repairs it.
"""
from __future__ import annotations

import contextvars
import logging
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Iterator

from django.apps import apps as global_apps
from django.db import router, transaction
from django.db.models.base import Model, ModelState
from django.db.models.deletion import Collector
from django.db.models.fields import _empty as _empty_field
from django.db.models.signals import class_prepared, post_delete, post_save, pre_save

logger = logging.getLogger(__name__)

#: The hash-ref shape stapel-cdn issues: ``<kind>/<64 hex>``. A value claims
#: only if it matches — URLs, Gravatar hashes, file keys and named (slug)
#: assets never do, which is what lets a polymorphic column be a ref field.
CDN_HASH_REF_RE = re.compile(r"^[a-z0-9_-]+/[0-9a-fA-F]{64}$")

#: The same shape found inside a longer string (a rich-text body, a URL);
#: used by the data audit, never to claim.
CDN_HASH_REF_SEARCH_RE = re.compile(
    r"(?<![A-Za-z0-9_-])[a-z0-9_-]+/[0-9a-fA-F]{64}(?![0-9A-Za-z])"
)

#: Field names that mean "this column holds media". One fact, owned here, read
#: by the boot check E003 and by ``stapel-cdn-lint`` CDN001. Exact names only:
#: a suffix rule would flag ``docker_image`` and friends.
MEDIA_FIELD_NAMES = frozenset({
    "attachment", "attachments",
    "avatar",
    "banner",
    "carousel_icon", "catalog_icon",
    "cover", "cover_image", "cover_media_id",
    "gallery",
    "icon",
    "image", "images",
    "logo",
    "media_id", "media_ids",
    "og_image",
    "photo", "photos",
    "picture", "pictures",
    "thumbnail",
})

#: Class attribute a model declares ``{field_name: reason}`` in, for a field
#: whose name is in the vocabulary but which holds something else.
EXEMPT_ATTR = "CDN_EXEMPT_FIELDS"

#: Instance-dict keys (never model attributes, so they cannot collide).
_STATE = "_stapel_cdn_claim_state"

_SKIP = object()


class UntrackedCdnRefWrite(RuntimeError):
    """A ref field was written by a path that bypasses the claim.

    ``QuerySet.update()`` and ``bulk_update()`` never call ``Field.pre_save``
    and send no signals, so the stored refs change and nothing publishes the
    claim — the media is destroyed after the CDN's unclaimed TTL.
    """


# ---------------------------------------------------------------------------
# Declaration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CdnClaim:
    """How a model's refs are claimed. Every field is optional.

    service, entity_type: the frozen identity of the claim key. Renaming
        either orphans every claim written under the old name, so libraries
        state them explicitly (and pin them in a test). Defaults: app label,
        model name.
    entity_id: attribute name or callable ``instance -> id``. Default: pk.
    live: predicate ``instance -> bool``; a non-live entity claims nothing
        (soft delete, tombstone, merged-away).
    watch: names of non-ref fields ``live`` / ``extra_refs`` / ``entity_id``
        read, so ``save(update_fields=[...])`` naming one re-evaluates the
        claim (and the stored-row read loads them).
    extra_refs: callable ``instance -> iterable[str]`` for refs living outside
        ref fields (block bodies, rich text); name its source fields in watch.
    proof: pytest node id of the sweep-survival test (read by the lint).
    """

    service: str | None = None
    entity_type: str | None = None
    entity_id: str | Callable[[Any], Any] | None = None
    live: Callable[[Any], bool] | None = None
    watch: tuple[str, ...] = ()
    extra_refs: Callable[[Any], Iterable[str]] | None = None
    proof: str | None = None

    def __post_init__(self):
        watch = self.watch
        if isinstance(watch, str):
            watch = (watch,)
        object.__setattr__(self, "watch", tuple(watch or ()))


@dataclass
class ResolvedClaim:
    """A model's claim with the defaults filled in."""

    model: type
    declared: CdnClaim
    service: str
    entity_type: str
    ref_fields: tuple = ()
    #: Field names (and attnames) whose write can move the claim.
    touch_names: frozenset = frozenset()
    #: Field names the stored-row read loads.
    read_names: tuple = ()
    #: Problems E005 reports (unknown names, non-callables).
    problems: list = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.model._meta.label


def _holds_refs(f) -> bool:
    return bool(getattr(f, "_cdn_holds_refs", False))


def ref_fields_of(model) -> tuple:
    """The concrete ``CdnRef*`` fields of *model* (inherited ones included)."""
    return tuple(f for f in model._meta.concrete_fields if _holds_refs(f))


def declared_claim(model) -> CdnClaim | None:
    declared = getattr(model, "cdn_claim", None)
    return declared if isinstance(declared, CdnClaim) else None


def _inherited_problem(what: str, name: str, meta) -> str:
    return (
        f"{what} names {name!r}, which lives on a multi-table-inheritance parent of "
        f"{meta.label}: the parent table is written through the parent's "
        "QuerySet, which this claim cannot guard. Declare the claim on the "
        "parent, or watch a field of the child"
    )


def resolve_claim(model) -> ResolvedClaim:
    """Fill in the defaults of *model*'s claim; never raises (E005 reports)."""
    meta = model._meta
    declared = declared_claim(model) or CdnClaim()
    refs = ref_fields_of(model)
    problems: list[str] = []

    touch: set[str] = set()
    read: list[str] = []
    for f in refs:
        touch.update({f.name, f.attname})
        read.append(f.name)

    def _field_named(name):
        try:
            return meta.get_field(name)
        except Exception:
            return None

    for name in declared.watch:
        f = _field_named(name) if isinstance(name, str) else None
        if f is None or not getattr(f, "concrete", False):
            problems.append(f"watch names {name!r}, which is not a concrete field of {meta.label}")
            continue
        if f not in meta.local_concrete_fields:
            problems.append(_inherited_problem("watch", name, meta))
            continue
        touch.update({f.name, f.attname})
        if f.name not in read:
            read.append(f.name)

    entity_id = declared.entity_id
    if isinstance(entity_id, str):
        f = _field_named(entity_id)
        if f is None:
            problems.append(f"entity_id names {entity_id!r}, which is not a field of {meta.label}")
        elif getattr(f, "concrete", False) and not f.primary_key and f not in meta.local_concrete_fields:
            problems.append(_inherited_problem("entity_id", entity_id, meta))
        else:
            touch.update({f.name, f.attname})
            if f.name not in read and not f.primary_key:
                read.append(f.name)
    elif entity_id is not None and not callable(entity_id):
        problems.append("entity_id must be a field name or a callable")

    for attr in ("live", "extra_refs"):
        value = getattr(declared, attr)
        if value is not None and not callable(value):
            problems.append(f"{attr} must be a callable, got {type(value).__name__}")
    for f in refs:
        refs_from = getattr(f, "refs_from", None)
        if refs_from is not None and not callable(refs_from):
            problems.append(f"{f.name}.refs_from must be a callable")

    service = declared.service or meta.app_label
    entity_type = declared.entity_type or meta.model_name
    for attr, value in (("service", service), ("entity_type", entity_type)):
        if not isinstance(value, str) or not value or "/" in value:
            problems.append(f"{attr} must be a non-empty string without '/', got {value!r}")

    return ResolvedClaim(
        model=model,
        declared=declared,
        service=str(service),
        entity_type=str(entity_type),
        ref_fields=refs,
        touch_names=frozenset(touch),
        read_names=tuple(read),
        problems=problems,
    )


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

#: concrete model -> its claim. Proxies resolve through their concrete model.
_REGISTRY: dict[type, ResolvedClaim] = {}


def is_claim_candidate(model) -> bool:
    """True when *model* would be registered: concrete, live, holds refs."""
    meta = model._meta
    if meta.abstract or meta.swapped or meta.proxy:
        return False
    if model.__module__ == "__fake__" or meta.apps is not global_apps:
        return False
    return bool(ref_fields_of(model)) or declared_claim(model) is not None


def registered_claims() -> list[ResolvedClaim]:
    """Every registered claim, in registration order."""
    return list(_REGISTRY.values())


def claim_for(model) -> ResolvedClaim | None:
    """The claim *model* (or the concrete model behind a proxy) is part of."""
    claim = _REGISTRY.get(model)
    if claim is None and getattr(model, "_meta", None) is not None and model._meta.proxy:
        claim = _REGISTRY.get(model._meta.concrete_model)
    return claim


def _claim_or_resolve(model) -> ResolvedClaim:
    return claim_for(model) or resolve_claim(model)


def claim_key(instance) -> tuple[str, str, str]:
    """``(service, entity_type, entity_id)`` of *instance*'s claim."""
    claim = _claim_or_resolve(type(instance))
    entity_id = claim.declared.entity_id
    if entity_id is None:
        value = instance.pk
    elif callable(entity_id):
        value = entity_id(instance)
    else:
        f = instance._meta.get_field(entity_id)
        value = getattr(instance, f.attname)
    return (claim.service, claim.entity_type, str(value))


def claim_refs(instance) -> frozenset[str]:
    """The refs *instance* claims: empty when it is not ``live``."""
    claim = _claim_or_resolve(type(instance))
    declared = claim.declared
    if declared.live is not None and not declared.live(instance):
        return frozenset()
    refs: set[str] = set()
    for f in claim.ref_fields:
        refs.update(f.refs_of(getattr(instance, f.attname)))
    if declared.extra_refs is not None:
        refs.update(
            r for r in (declared.extra_refs(instance) or ())
            if isinstance(r, str) and CDN_HASH_REF_RE.match(r)
        )
    return frozenset(refs)


def _on_class_prepared(sender, **kwargs):
    model = sender
    meta = model._meta
    if meta.proxy and not meta.abstract:
        if meta.concrete_model in _REGISTRY:
            _connect(model)
        return
    if not is_claim_candidate(model):
        return
    claim = resolve_claim(model)
    _REGISTRY[model] = claim
    _guard_claim_inputs(claim)
    _connect(model)


class _ClaimInputFieldMixin:
    """Tracks writes of a non-ref field a claim reads (``watch``, ``entity_id``).

    ``QuerySet.update(status="live")`` on a soft-delete holder would restore
    the row without re-claiming its refs; the same guard as the ref fields
    refuses it. Installed by swapping the field instance's class for a
    subclass with the SAME module and qualname, so ``deconstruct()`` and
    migrations see the original field.
    """

    _cdn_claim_input = True

    def pre_save(self, model_instance, add):
        from .fields import TrackedRefValue

        value = super().pre_save(model_instance, add)
        if hasattr(value, "resolve_expression"):
            return value  # F()/Func: the compiler must see the expression itself
        return TrackedRefValue(value)

    def __reduce__(self):
        # An unbound clone is pickled by class; the guarded subclass shares its
        # qualname with the base, so pickle would refuse it. Rebuild as the base.
        reduced = super().__reduce__()
        if reduced[0] is _empty_field and reduced[1] and reduced[1][0] is type(self):
            reduced = (reduced[0], (type(self)._cdn_base,), *reduced[2:])
        return reduced

    def get_db_prep_save(self, value, connection):
        from .fields import TrackedRefValue

        if isinstance(value, TrackedRefValue):
            value = value.value
        elif not (hasattr(value, "as_sql") or hasattr(value, "resolve_expression")):
            untracked_write(self, value)
        return super().get_db_prep_save(value, connection)


_GUARDED_CLASSES: dict[type, type] = {}


def _guarded_class(cls: type) -> type:
    if getattr(cls, "_cdn_claim_input", False):
        return cls
    guarded = _GUARDED_CLASSES.get(cls)
    if guarded is None:
        guarded = type(cls.__name__, (_ClaimInputFieldMixin, cls), {
            "__module__": cls.__module__,
            "__qualname__": cls.__qualname__,
            "_cdn_base": cls,
        })
        _GUARDED_CLASSES[cls] = guarded
    return guarded


def _guard_claim_inputs(claim: ResolvedClaim) -> None:
    meta = claim.model._meta
    names = list(claim.declared.watch)
    if isinstance(claim.declared.entity_id, str):
        names.append(claim.declared.entity_id)
    for name in names:
        try:
            f = meta.get_field(name)
        except Exception:
            continue  # E005 reports it
        if not getattr(f, "concrete", False) or f.primary_key or _holds_refs(f):
            continue
        if f not in meta.local_concrete_fields:
            continue  # an MTI parent's field: E005 reports it
        f.__class__ = _guarded_class(type(f))


def _connect(model) -> None:
    uid = f"stapel_cdn_claims:{model._meta.label_lower}"
    pre_save.connect(_pre_save, sender=model, weak=False, dispatch_uid=f"{uid}:pre_save")
    post_save.connect(_post_save, sender=model, weak=False, dispatch_uid=f"{uid}:post_save")
    post_delete.connect(_post_delete, sender=model, weak=False, dispatch_uid=f"{uid}:post_delete")


class_prepared.connect(_on_class_prepared, weak=False, dispatch_uid="stapel_cdn_claims:class_prepared")


# ---------------------------------------------------------------------------
# Publishing
# ---------------------------------------------------------------------------


def _publish(key: tuple[str, str, str], old: frozenset, new: frozenset):
    from .ref_sync import sync_cdn_refs

    service, entity_type, entity_id = key
    result = sync_cdn_refs(service, entity_type, entity_id, sorted(old), sorted(new))
    if not result.ok:
        _count_failure(service, entity_type)
    return result


def _publish_guarded(key, old: frozenset, new: frozenset) -> None:
    """``_publish`` that never raises: a claim never fails a committed write.

    A publisher exception is counted and logged at ERROR; the row stays
    committed and ``cdn_claims_sync`` repairs the claim.
    """
    try:
        _publish(key, old, new)
    except Exception:
        _count_failure(key[0], key[1])
        logger.error(
            "cdn claims: publishing the claim for %s/%s/%s failed; "
            "left to cdn_claims_sync",
            *key, exc_info=True,
        )


def _count_failure(service: str, entity_type: str) -> None:
    try:
        from stapel_core.observability import metrics

        metrics.counter(
            "cdn_claim_publish_failures_total",
            labels={"service": service, "entity_type": entity_type},
            description="CDN claim publishes that failed; repaired by cdn_claims_sync.",
        )
    except Exception:  # pragma: no cover - metrics never break a write
        logger.debug("cdn claim failure counter unavailable", exc_info=True)


def _schedule(using, old_key, old_refs, new_key, new_refs) -> None:
    """Publish the move from (old_key, old_refs) to (new_key, new_refs) on commit.

    Under one key the publish RE-ASSERTS: ``old = stored - new`` and ``new`` is
    the full current set, not the diff. The CDN applies both halves
    idempotently, so whichever writer commits last claims everything its row
    holds — two writers racing on stale baselines cannot leave a held ref
    unclaimed.
    """
    old_refs = frozenset(old_refs or ())
    new_refs = frozenset(new_refs or ())
    events: list[tuple] = []
    if old_key is None or old_key == new_key:
        released = old_refs - new_refs
        if released or new_refs:
            events.append((new_key, released, new_refs))
    else:
        if old_refs:
            events.append((old_key, old_refs, frozenset()))
        if new_refs:
            events.append((new_key, frozenset(), new_refs))
    for key, old, new in events:
        transaction.on_commit(
            lambda key=key, old=old, new=new: _publish_guarded(key, old, new),
            using=using,
            robust=True,
        )


# ---------------------------------------------------------------------------
# Signal receivers and the field hooks
# ---------------------------------------------------------------------------

#: Set while a sanctioned helper writes (``update``, ``bulk_update``).
_SANCTIONED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "stapel_cdn_claims_sanctioned", default=False
)
#: Test-gate override of ``UNTRACKED_WRITE`` (``stapel_core.testing``).
_FORCED_MODE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "stapel_cdn_claims_forced_mode", default=None
)


def _stored_state(claim: ResolvedClaim, instance, using):
    """``(key, refs)`` of the row as stored, or ``(None, ∅)`` when there is none."""
    model = claim.model
    pk = instance.pk
    if pk is None:
        return None, frozenset()
    pk_field = model._meta.pk
    if instance._state.adding and (pk_field.has_default() or pk_field.has_db_default()):
        # Django itself skips the UPDATE attempt here: the pk was generated.
        return None, frozenset()
    stored = (
        model._base_manager.db_manager(using)
        .filter(pk=pk)
        .only(*claim.read_names)
        .first()
    )
    if stored is None:
        return None, frozenset()
    return claim_key(stored), claim_refs(stored)


_SAVE_BASE_CODE = Model.save_base.__code__


def _save_base_frame(*, instance=None, model=None):
    """The ``Model.save_base`` frame on the current stack saving *instance*
    (or an instance of *model*), else None.

    The claim's per-save state is read from the stack, never kept in a
    variable a failed save could leave behind: a save that raises after the
    pre_save signal has no frame left, so nothing it marked outlives it.
    """
    frame = sys._getframe(2)
    while frame is not None:
        if frame.f_code is _SAVE_BASE_CODE:
            obj = frame.f_locals.get("self")
            if instance is not None and obj is instance:
                return frame
            if model is not None and isinstance(obj, model):
                return frame
        frame = frame.f_back
    return None


def _pre_save(sender, instance, raw=False, using=None, update_fields=None, **kwargs):
    claim = claim_for(sender)
    if claim is None:
        return
    state: dict = {}
    if update_fields is not None and not (set(update_fields) & claim.touch_names):
        state["pending"] = _SKIP
    else:
        state["pending"] = _stored_state(claim, instance, using)
    instance.__dict__[_STATE] = state


def _post_save(sender, instance, created=False, raw=False, using=None, **kwargs):
    state = instance.__dict__.pop(_STATE, None)
    if state is None:
        return
    pending = state.get("pending")
    if pending is _SKIP or pending is None:
        return
    old_key, old_refs = pending
    _schedule(using, old_key, old_refs, claim_key(instance), claim_refs(instance))


def _post_delete(sender, instance, using=None, **kwargs):
    if claim_for(sender) is None:
        return
    refs = claim_refs(instance)
    if refs:
        _schedule(using, claim_key(instance), refs, claim_key(instance), frozenset())


def field_pre_save(field, instance) -> None:
    """``Field.pre_save`` hook: claims an instance no ``pre_save`` signal saw.

    That instance is being inserted by ``bulk_create()``. Its pk may not exist
    yet, so the claim is computed on commit, additively.
    """
    if _STATE in instance.__dict__:
        if _save_base_frame(instance=instance) is not None:
            return  # an ordinary save: post_save publishes
        # Left behind by a save that raised after pre_save: not this write's.
        instance.__dict__.pop(_STATE, None)
    model = type(instance)
    claim = claim_for(model)
    # Once per instance, not once per ref field: the claim is the union.
    if claim is None or not claim.ref_fields or field is not claim.ref_fields[0]:
        return
    using = instance._state.db or router.db_for_write(model, instance=instance)

    def _claim_inserted():
        if instance.pk is None:
            logger.warning(
                "cdn claims: %s inserted by bulk_create without a returned pk; "
                "its claim is left to cdn_claims_sync.",
                model._meta.label,
            )
            return
        refs = claim_refs(instance)
        if refs:
            _publish_guarded(claim_key(instance), frozenset(), refs)

    if transaction.get_connection(using).in_atomic_block:
        transaction.on_commit(_claim_inserted, using=using, robust=True)
    else:
        # Autocommit: on_commit would run NOW, before the INSERT and before
        # an auto pk exists. bulk_create marks each object inserted
        # (``_state.adding = False``) right after its pk is set and the
        # statement has committed; that is the hook.
        _on_inserted(instance, _claim_inserted)


class _InsertWatchState(ModelState):
    """``ModelState`` that runs a callback when the object is marked inserted."""

    @property
    def adding(self):
        return self.__dict__.get("_watch_adding", True)

    @adding.setter
    def adding(self, value):
        self.__dict__["_watch_adding"] = value
        if value:
            return
        callback = self.__dict__.pop("_watch_callback", None)
        self.__dict__.pop("_watch_adding", None)
        self.__class__ = ModelState
        self.adding = value
        if callback is not None:
            try:
                callback()
            except Exception:  # a claim never fails the write
                logger.warning("cdn claims: claiming a bulk-created row failed", exc_info=True)


def _on_inserted(instance, callback) -> None:
    state = instance._state
    if type(state) is not ModelState:
        return
    adding = state.adding
    state.__class__ = _InsertWatchState
    state.__dict__.pop("adding", None)
    state.__dict__["_watch_adding"] = adding
    state.__dict__["_watch_callback"] = callback


def _untracked_mode() -> str:
    forced = _FORCED_MODE.get()
    if forced:
        return forced
    from .conf import claims_settings

    mode = str(claims_settings.UNTRACKED_WRITE or "error").lower()
    return mode if mode in ("error", "warn") else "error"


_COLLECTOR_DELETE_CODE = Collector.delete.__code__


def _in_deletion_collector() -> bool:
    """``Collector.delete`` is on this stack: the write is a deletion's."""
    frame = sys._getframe(2)
    while frame is not None:
        if frame.f_code is _COLLECTOR_DELETE_CODE:
            return True
        frame = frame.f_back
    return False


def _in_raw_save(model) -> bool:
    """A fixture (``raw=True``) save of *model* is running on this stack:
    Django skips ``Field.pre_save`` for it, and it is claimed by the signals."""
    frame = _save_base_frame(model=model)
    while frame is not None:
        if frame.f_locals.get("raw"):
            return True
        frame = frame.f_back
        while frame is not None and frame.f_code is not _SAVE_BASE_CODE:
            frame = frame.f_back
    return False


def untracked_write(field, value=None) -> None:
    """``get_db_prep_save`` without ``pre_save``: refuse (or warn).

    Only for registered claim models — historical (migration) models and
    unbound fields are not guarded.
    """
    model = getattr(field, "model", None)
    if model is None or claim_for(model) is None:
        return
    if _SANCTIONED.get():
        return
    if _in_raw_save(model):
        return
    holds_refs = _holds_refs(field)
    if not holds_refs and field.is_relation and _in_deletion_collector():
        # The SET_NULL / SET_DEFAULT / SET(...) update of a deletion writes
        # this way, whatever the value, and cannot be routed elsewhere; it can
        # only move a claim to a stale key (a leak). Named residual; the
        # reconcile re-asserts.
        return
    what = "a CDN ref field" if holds_refs else "a field its CDN claim reads (watch / entity_id)"
    message = (
        f"{model._meta.label}.{field.name} is {what}, written without "
        "Field.pre_save (QuerySet.update() or bulk_update()): the row changes "
        "and no claim is published, so the CDN can destroy media the row "
        "holds after its unclaimed TTL. Use stapel_core.django.cdn.claims."
        "update(queryset, **values) or claims.bulk_update(objs, fields), which "
        "publish the claims."
    )
    if _untracked_mode() == "warn":
        logger.warning(message)
        return
    raise UntrackedCdnRefWrite(message)


class force_untracked_write_mode:
    """Context manager overriding ``UNTRACKED_WRITE`` (the test gate)."""

    def __init__(self, mode: str | None):
        self.mode = mode
        self._token = None

    def __enter__(self):
        self._token = _FORCED_MODE.set(self.mode)
        return self

    def __exit__(self, *exc):
        _FORCED_MODE.reset(self._token)
        return False


# ---------------------------------------------------------------------------
# Sanctioned bulk writes
# ---------------------------------------------------------------------------

_CHUNK = 500


def _chunks(items: list, size: int = _CHUNK) -> Iterator[list]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _snapshot(claim: ResolvedClaim, pks: list, using) -> dict:
    out: dict = {}
    manager = claim.model._base_manager.db_manager(using)
    for chunk in _chunks(pks):
        for obj in manager.filter(pk__in=chunk).only(*claim.read_names):
            out[obj.pk] = (claim_key(obj), claim_refs(obj))
    return out


def _publish_diffs(using, before: dict, after: dict) -> None:
    for pk in set(before) | set(after):
        old_key, old_refs = before.get(pk, (None, frozenset()))
        new_key, new_refs = after.get(pk, (old_key, frozenset()))
        if new_key is None:
            continue
        _schedule(using, old_key, old_refs, new_key, new_refs)


def update(queryset, **values) -> int:
    """``queryset.update(**values)`` that publishes every row's claim diff.

    Reads the affected rows' claims, writes, reads them again, and publishes
    the differences on commit — inside one transaction.
    """
    model = queryset.model
    claim = claim_for(model)
    if claim is None:
        return queryset.update(**values)
    using = queryset.db
    with transaction.atomic(using=using):
        pks = list(queryset.values_list("pk", flat=True))
        before = _snapshot(claim, pks, using)
        token = _SANCTIONED.set(True)
        try:
            count = 0
            for chunk in _chunks(pks):
                count += model._base_manager.db_manager(using).filter(pk__in=chunk).update(**values)
        finally:
            _SANCTIONED.reset(token)
        after = _snapshot(claim, pks, using)
        _publish_diffs(using, before, after)
    return count


def bulk_update(objs, fields, batch_size=None, *, using=None) -> int:
    """``Model.objects.bulk_update(objs, fields)`` that publishes the claim diffs."""
    objs = list(objs)
    if not objs:
        return 0
    model = type(objs[0])
    claim = claim_for(model)
    manager = model._base_manager
    if claim is None:
        return manager.db_manager(using).bulk_update(objs, fields, batch_size=batch_size)
    using = using or router.db_for_write(model)
    with transaction.atomic(using=using):
        pks = [o.pk for o in objs]
        before = _snapshot(claim, pks, using)
        token = _SANCTIONED.set(True)
        try:
            count = manager.db_manager(using).bulk_update(objs, fields, batch_size=batch_size)
        finally:
            _SANCTIONED.reset(token)
        after = _snapshot(claim, pks, using)
        _publish_diffs(using, before, after)
    return count


# ---------------------------------------------------------------------------
# Reconcile: re-assert claims additively
# ---------------------------------------------------------------------------


@dataclass
class ResyncResult:
    """What one additive pass over one model planned and achieved."""

    model: str
    scanned: int = 0
    claims: int = 0
    refs: int = 0
    published: int = 0
    failed: int = 0
    added: int = 0
    unresolved: int = 0
    unresolved_refs: list = field(default_factory=list)
    measured: bool = True

    def as_dict(self) -> dict:
        return {
            "model": self.model,
            "scanned": self.scanned,
            "claims": self.claims,
            "refs": self.refs,
            "published": self.published,
            "failed": self.failed,
            "added": self.added if self.measured else None,
            "unresolved": self.unresolved if self.measured else None,
            "measured": self.measured,
        }


def iter_claims(queryset, *, chunk_size: int = _CHUNK) -> Iterator[tuple[tuple, frozenset]]:
    """``(key, refs)`` for every row of *queryset* that claims something.

    The one planner both the dry run and the apply count with.
    """
    claim = _claim_or_resolve(queryset.model)
    qs = queryset.only(*claim.read_names) if claim.read_names else queryset
    for obj in qs.iterator(chunk_size=chunk_size):
        yield claim_key(obj), claim_refs(obj)


def _function_reachable() -> bool:
    from stapel_core.comm.functions import function_unreachable_reason

    try:
        return function_unreachable_reason("cdn.refs_sync") is None
    except Exception:
        return False


def _assert_one(key, refs, *, measured: bool) -> tuple[bool, int, list]:
    """Assert one claim additively. Returns ``(ok, added, unresolved_refs)``."""
    service, entity_type, entity_id = key
    payload = {
        "service": service,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "old_hashes": [],
        "new_hashes": sorted(refs),
    }
    if measured:
        from stapel_core.comm import call

        try:
            result = call("cdn.refs_sync", payload)
        except Exception as exc:
            logger.warning("cdn_claims_sync: cdn.refs_sync failed for %s/%s/%s: %s",
                           service, entity_type, entity_id, exc)
            _count_failure(service, entity_type)
            return False, 0, []
        result = result if isinstance(result, dict) else {}
        return True, int(result.get("added") or 0), list(result.get("errors") or [])
    result = _publish(key, frozenset(), frozenset(refs))
    return bool(result.ok), 0, list(result.errors or [])


def resync(queryset, *, dry_run: bool = False, limit: int | None = None,
           measure: bool | None = None) -> ResyncResult:
    """Re-assert the claims of *queryset*'s rows additively (``old=[]``).

    Can only add claims, never release; safe to run any number of times. With
    the ``cdn.refs_sync`` Function reachable the result is MEASURED (``added``
    = claims that were missing, ``unresolved`` = refs whose media no longer
    exists); otherwise it falls back to the bus publish and is unmeasured.
    Also the tail of a data migration that rewrote refs on historical models.
    """
    if not hasattr(queryset, "model"):
        queryset = queryset._base_manager.all()  # a model class
    measured = False if dry_run else (_function_reachable() if measure is None else measure)
    result = ResyncResult(model=queryset.model._meta.label, measured=measured)
    for key, refs in iter_claims(queryset):
        if limit is not None and result.scanned >= limit:
            break
        result.scanned += 1
        if not refs:
            continue
        result.claims += 1
        result.refs += len(refs)
        if dry_run:
            continue
        ok, added, unresolved = _assert_one(key, refs, measured=measured)
        if not ok:
            result.failed += 1
            continue
        result.published += 1
        result.added += added
        result.unresolved += len(unresolved)
        result.unresolved_refs.extend(unresolved)
    return result


def timestamp_field(model):
    """The ``auto_now`` (preferred) or ``auto_now_add`` field of *model*, or None."""
    fields = model._meta.concrete_fields
    for attr in ("auto_now", "auto_now_add"):
        for f in fields:
            if getattr(f, attr, False):
                return f
    return None


def exempt_fields(model) -> dict[str, str]:
    """``{field_name: reason}`` a model (or the project, for a third-party
    model) declares as holding something other than CDN refs.

    ``STAPEL_CDN_CLAIMS["EXEMPT_FIELDS"]`` takes ``"app_label.ModelName.field"``
    keys, for models the project cannot edit. Reasons are returned as given;
    callers treat an empty reason as no exemption.
    """
    out: dict[str, str] = {}
    declared = getattr(model, EXEMPT_ATTR, None)
    if isinstance(declared, dict):
        out.update({str(k): v for k, v in declared.items()})
    from .conf import claims_settings

    project = claims_settings.EXEMPT_FIELDS or {}
    if isinstance(project, dict):
        prefix = f"{model._meta.label}."
        prefix_lower = prefix.lower()
        for key, reason in project.items():
            if not isinstance(key, str):
                continue
            if key.startswith(prefix) or key.lower().startswith(prefix_lower):
                out[key[len(prefix):]] = reason
    return out


def is_exempt(model, field_name: str) -> bool:
    reason = exempt_fields(model).get(field_name)
    return isinstance(reason, str) and bool(reason.strip())


__all__ = [
    "CDN_HASH_REF_RE",
    "CDN_HASH_REF_SEARCH_RE",
    "EXEMPT_ATTR",
    "MEDIA_FIELD_NAMES",
    "CdnClaim",
    "ResolvedClaim",
    "ResyncResult",
    "UntrackedCdnRefWrite",
    "bulk_update",
    "claim_for",
    "claim_key",
    "claim_refs",
    "exempt_fields",
    "force_untracked_write_mode",
    "is_claim_candidate",
    "is_exempt",
    "iter_claims",
    "ref_fields_of",
    "registered_claims",
    "resolve_claim",
    "resync",
    "timestamp_field",
    "update",
]
