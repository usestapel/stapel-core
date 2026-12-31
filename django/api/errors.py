"""
Unified error response format for all Stapel Django services.

Provides:
- StapelError dataclass for structured errors
- StapelErrorResponse helper to create DRF Response objects
- COMMON_ERRORS dict of standard error keys and templates
- Helper functions for common HTTP error responses
- ErrorKeysView base class for serving error key dictionaries
"""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, Optional

from rest_framework.exceptions import ErrorDetail as DRFErrorDetail
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response

from stapel_core.conf import AppSettings
from stapel_core.django.api.permissions import IsServiceRequest, IsStaffUser  # noqa: F401
from stapel_core.django.api.serializers import StapelDataclassSerializer

if TYPE_CHECKING:
    from .error_keys_view import ErrorKeysView  # noqa: F401

# =============================================================================
# Standard Error Key Constants
# =============================================================================

ERR_400_BAD_REQUEST = "error.400.bad_request"
ERR_401_UNAUTHORIZED = "error.401.unauthorized"
ERR_402_PAYMENT_REQUIRED = "error.402.payment_required"
ERR_403_FORBIDDEN = "error.403.forbidden"
ERR_403_DELEGATION_SCOPE = "error.403.delegation_scope"
ERR_404_NOT_FOUND = "error.404.not_found"
ERR_405_METHOD_NOT_ALLOWED = "error.405.method_not_allowed"
ERR_406_NOT_ACCEPTABLE = "error.406.not_acceptable"
ERR_408_REQUEST_TIMEOUT = "error.408.request_timeout"
ERR_409_CONFLICT = "error.409.conflict"
ERR_409_ACCOUNT_MISMATCH = "error.409.account_mismatch"
ERR_410_GONE = "error.410.gone"
ERR_413_PAYLOAD_TOO_LARGE = "error.413.payload_too_large"
ERR_415_UNSUPPORTED_MEDIA_TYPE = "error.415.unsupported_media_type"
ERR_422_UNPROCESSABLE_ENTITY = "error.422.unprocessable_entity"
ERR_423_LOCKED = "error.423.locked"
ERR_429_TOO_MANY_REQUESTS = "error.429.too_many_requests"
ERR_429_RATE_LIMIT = "error.429.rate_limit"
ERR_400_VALIDATION_ERROR = "error.400.validation_error"
ERR_400_EXPECTED_LIST = "error.400.expected_list"
ERR_400_TOO_MANY_IDS = "error.400.too_many_ids"
ERR_400_INVALID_AD_ID = "error.400.invalid_ad_id"
ERR_400_EXPECTED_ACCOUNT_INVALID = "error.400.expected_account_invalid"
ERR_404_AD_NOT_FOUND = "error.404.ad_not_found"
ERR_500_INTERNAL = "error.500.internal"
ERR_503_MANDATE_UNAVAILABLE = "error.503.mandate_unavailable"

# =============================================================================
# Standard Error Keys
# =============================================================================

COMMON_ERRORS = {
    # 4xx Client Errors
    ERR_400_BAD_REQUEST: "Bad request",
    ERR_401_UNAUTHORIZED: "Authentication required",
    ERR_402_PAYMENT_REQUIRED: "Payment required",
    ERR_403_FORBIDDEN: "You do not have permission to perform this action",
    # A delegated token (stapel_core.django.jwt.delegation) is valid, but the
    # method is not read-only or the path is outside its scopes.
    ERR_403_DELEGATION_SCOPE: "This delegated access does not cover this request",
    ERR_404_NOT_FOUND: "Requested resource not found",
    ERR_405_METHOD_NOT_ALLOWED: "Method not allowed",
    ERR_406_NOT_ACCEPTABLE: "Not acceptable",
    ERR_408_REQUEST_TIMEOUT: "Request timeout",
    ERR_409_CONFLICT: "Resource already exists",
    # X-Stapel-Expected-Account (stapel_core.django.jwt.expected_account). One
    # answer whether another account or nobody is signed in.
    ERR_409_ACCOUNT_MISMATCH: "This request was made for an account that is not signed in here",
    ERR_410_GONE: "Resource has been permanently removed",
    ERR_413_PAYLOAD_TOO_LARGE: "Request body is too large",
    ERR_415_UNSUPPORTED_MEDIA_TYPE: "Unsupported media type",
    ERR_422_UNPROCESSABLE_ENTITY: "Unprocessable entity",
    ERR_423_LOCKED: "Resource is locked",
    ERR_429_TOO_MANY_REQUESTS: "Too many requests. Please try again later.",
    ERR_429_RATE_LIMIT: "Too many attempts. Try again in {retry_after_display} ({retry_after} s, about {retry_after_minutes} min).",
    # Field-level validation (400)
    ERR_400_VALIDATION_ERROR: "Validation error",
    ERR_400_EXPECTED_LIST: "Expected a list of items",
    # A batch endpoint bounds its id list and refuses past the bound, never
    # truncates; both numbers travel so the client can split the request.
    ERR_400_TOO_MANY_IDS: "Too many ids: {requested} requested, at most {limit} per batch request",
    ERR_400_INVALID_AD_ID: "Invalid advertisement ID",
    ERR_400_EXPECTED_ACCOUNT_INVALID: "The expected account is not a valid account id",
    ERR_404_AD_NOT_FOUND: "Listing not found",
    # Universal field validation — DRF error codes mapped to localizable keys.
    # Params always include {field}; some include {max_length}, {min_length}, etc.
    "error.400.field.required": "{field} is required",
    "error.400.field.null": "{field} may not be null",
    "error.400.field.blank": "{field} may not be blank",
    "error.400.field.max_length": "{field} must be at most {max_length} characters",
    "error.400.field.min_length": "{field} must be at least {min_length} characters",
    "error.400.field.max_value": "{field} must be at most {max_value}",
    "error.400.field.min_value": "{field} must be at least {min_value}",
    "error.400.field.invalid": "{field} is invalid",
    "error.400.field.invalid_choice": "{field} is not a valid choice",
    "error.400.field.does_not_exist": "{field} does not exist",
    "error.400.field.unique": "{field} must be unique",
    # 5xx Server Errors
    ERR_500_INTERNAL: "Something went wrong",
    # The mandate question could not be asked. Never 403: "you hold no
    # mandate" is a verdict about the caller, this is a fact about the
    # deployment, and a client that cannot tell them apart retries the wrong
    # one. See stapel_core.django.mandate.
    ERR_503_MANDATE_UNAVAILABLE: "Cannot verify workspace mandate right now",
}


# =============================================================================
# Global Error Registry
# =============================================================================

_GLOBAL_REGISTRY = dict(COMMON_ERRORS)

# =============================================================================
# What language a registry template is written in
# =============================================================================
#
# ``error`` is a fallback/debug sentence and ``error_language`` is the label a
# client gates on before printing it verbatim (@stapel/core 0.26.1 compares it
# to the UI locale with ``===`` and prints on a match). A wrong label is
# therefore not cosmetic — it is the trigger.
#
# Registry templates are plain Python strings: nothing translates them, so a
# registry-sourced ``error`` is in whatever language it was WRITTEN in, which
# has nothing to do with the locale of the request that produced it. Labelling
# it with the active locale — what this library did until 0.62.0 — states, of
# a sentence like "Requested resource not found", that it is Russian.
#
# So the label is a property of the TEMPLATE, declared where the template is
# registered, and never guessed from the request.

#: The language core's own :data:`COMMON_ERRORS` are written in. A fact about
#: strings in this file, not an assumption about anyone else's — and the same
#: fact ``errors.json`` already states by naming the template field ``en``.
CORE_TEMPLATE_LANGUAGE = "en"

#: ``code -> BCP-47-ish language tag`` for every key whose registrant said so.
_LANGUAGE_REGISTRY: Dict[str, str] = {}

#: "Nobody declared a language for this key." Distinct from ``""``, which is
#: the deliberate "unknown — do not trust ``error``".
_UNDECLARED = None

core_error_settings = AppSettings(
    "STAPEL_CORE",
    defaults={
        # What an UNDECLARED registry template's language is. Three states,
        # each one line in a settings module:
        #
        #   None (default)  per-key: a template's declared language, and ""
        #                   for one nobody declared. Never states anything
        #                   untrue, and core's own keys stay honestly "en".
        #   ""              fail closed everywhere: every registry-sourced
        #                   error is labelled unknown, declarations included,
        #                   so no client ever prints a registry sentence
        #                   verbatim and all of them translate from
        #                   localizable_error+params — the canon anyway. Costs
        #                   the verbatim fallback even where it was correct.
        #   "<tag>"         assume undeclared templates are written in <tag>
        #                   (e.g. "en", which is what registering under a
        #                   field named `en` already claims). Declarations
        #                   still win. Costs a wrong label for any host that
        #                   registers another language without declaring it.
        "ERROR_REGISTRY_LANGUAGE": _UNDECLARED,
    },
    # A stray STAPEL_CORE_ERROR_REGISTRY_LANGUAGE in the environment must not
    # decide whether clients print server sentences to users.
    no_env=("ERROR_REGISTRY_LANGUAGE",),
)

# =============================================================================
# Remediation registry (machine-readable "what to do" hints)
# =============================================================================
#
# Each error key carries an optional *remediation* — a machine-readable hint,
# from a finite vocabulary, that tells a frontend/LLM how a user (or agent) can
# recover from the error. It is the declarative counterpart of the `en` template
# and, together with `status` + `params`, is emitted into the ``errors.json``
# codegen artifact (``generate_error_keys``) the frontend consumes.
#
# A module declares remediation alongside its keys via ``register_service_errors``
# (``remediation=`` map). It is *optional*: any key without an explicit
# declaration falls back to :func:`default_remediation`, a status+name heuristic,
# so the artifact carries a remediation for every key by construction.

#: The finite remediation vocabulary (frontend-core-architecture §2.5). A host
#: maps each to UX: retryable → "try again"; ``wait_and_retry`` → a timer from
#: ``params.retry_after_minutes``; ``verify`` → the step-up seam; ``fix_input``
#: → highlight the offending field; ``reauthenticate`` → re-login;
#: ``contact_support`` / ``bug`` → escalate.
REMEDIATION_VOCAB = frozenset(
    {
        "retry",
        "wait_and_retry",
        "reauthenticate",
        "verify",
        "fix_input",
        "contact_support",
        "bug",
    }
)

#: code -> remediation (explicit declarations only; heuristic fills the rest).
_REMEDIATION_REGISTRY: Dict[str, str] = {}

# =============================================================================
# Declared param types — what a response's ``params`` carry, beyond the template
# =============================================================================
#
# ``errors.json`` lists a code's params from its en template. A template names
# what a sentence reads, not everything an answer carries: a 429 answer
# carries ``retry_after`` in seconds whether or not the sentence prints it, and
# a typed client needs to know it is an integer. A declaration
# (``register_service_errors(..., param_types=...)``) adds the names the
# template leaves out and types every name it covers; ``errors.json`` emits
# them as ``param_types`` (the field a generated client reads).

#: Types a declared param may have (JSON Schema primitive names).
PARAM_TYPES = frozenset({"string", "integer", "number", "boolean"})

#: code -> {param: type} (explicit declarations only).
_PARAM_TYPE_REGISTRY: Dict[str, Dict[str, str]] = {}

#: Core's own declarations: the three params ``error_429_rate_limit`` builds.
RETRY_PARAM_TYPES: Dict[str, str] = {
    "retry_after": "integer",
    "retry_after_display": "string",
    "retry_after_minutes": "integer",
}
_PARAM_TYPE_REGISTRY[ERR_429_RATE_LIMIT] = dict(RETRY_PARAM_TYPES)
_PARAM_TYPE_REGISTRY[ERR_400_TOO_MANY_IDS] = {"requested": "integer", "limit": "integer"}
# Retrying an out-of-scope delegated request never succeeds: the caller asked
# for something the user did not delegate, which is the caller's defect.
_REMEDIATION_REGISTRY[ERR_403_DELEGATION_SCOPE] = "bug"
_REMEDIATION_REGISTRY[ERR_400_EXPECTED_ACCOUNT_INVALID] = "bug"
# Never "retry": the same request is refused until the signed-in account is
# the one it names.
_REMEDIATION_REGISTRY[ERR_409_ACCOUNT_MISMATCH] = "reauthenticate"

#: code -> package that re-registered a key another package owns with a
#: different en text, without claiming it. The owner's translations were made
#: from the owner's text, so in that instance they lag the source; the
#: registry/catalog pairing gate (``check_registry_catalog_pairing``) reports
#: them as stale at every ``generate_error_keys`` emission.
_TEXT_OVERRIDES: Dict[str, str] = {}


def _validate_param_types(code: str, declared) -> Dict[str, str]:
    if not isinstance(declared, dict) or not declared:
        raise ValueError(
            f"param_types for {code!r} must be a non-empty {{param: type}} map"
        )
    out: Dict[str, str] = {}
    for name, kind in declared.items():
        if not isinstance(name, str) or not name.isidentifier():
            raise ValueError(f"param_types for {code!r}: {name!r} is not a param name")
        if kind not in PARAM_TYPES:
            raise ValueError(
                f"param_types for {code!r}: {name!r} has type {kind!r} — "
                f"must be one of {sorted(PARAM_TYPES)}"
            )
        out[name] = kind
    return out

# =============================================================================
# Ownership registry — who is responsible for a key's canonical text
# =============================================================================
#
# The en text of a key is a merge (later `register_service_errors` wins — the
# fork-free override seam, i18n-shipping.md §3). *Ownership* is the other
# question, and it is not the same one: which package is responsible for
# translating the key, i.e. which module's `translations/errors.<lang>.json`
# must carry it. Without this the catalog gate cannot tell "my key" from "a key
# I am shadowing", which is how the fleet ended up with core's 41 cross-cutting
# keys re-translated in full inside every module that shipped a catalog.
#
# Resolution, deliberately NOT later-wins:
#
# * an explicit ``owner=`` is a deliberate claim and always wins — this is how
#   core pins its own cross-cutting keys regardless of import order (a module
#   re-registering `error.400.captcha_invalid` with its own wording must not
#   become its owner);
# * an inferred owner (the caller's top-level package) is recorded only for a
#   key nobody owns yet — first registrant wins, so re-registering someone
#   else's key overrides the TEXT without stealing the RESPONSIBILITY.
_OWNER_REGISTRY: Dict[str, str] = {}

#: The package that owns every key core itself registers.
CORE_OWNER = "stapel_core"


def _infer_owner() -> Optional[str]:
    """Top-level package of the caller of ``register_service_errors``."""
    import inspect

    frame = inspect.currentframe()
    try:
        # 0 = here, 1 = register_service_errors, 2+ = the caller we want.
        for _ in range(2):
            if frame is None:
                return None
            frame = frame.f_back
        while frame is not None:
            name = frame.f_globals.get("__name__", "")
            if name and name != __name__:
                return name.split(".")[0]
            frame = frame.f_back
        return None
    finally:
        del frame


def register_service_errors(
    errors: dict,
    remediation: Optional[dict] = None,
    owner: Optional[str] = None,
    language: Optional[str] = None,
    param_types: Optional[dict] = None,
):
    """Register service-specific errors into the global registry.

    ``errors`` is a ``code -> en`` map (same map the runtime ``/error-keys/``
    view serves). ``remediation`` is an optional ``code -> remediation`` map: a
    machine-readable recovery hint from :data:`REMEDIATION_VOCAB`. Every key in
    ``remediation`` must be present in ``errors`` (or already registered — a
    hint for another package's key needs no copy of its text) and carry a
    value from the vocabulary; keys left undeclared fall back to
    :func:`default_remediation`.

    ``param_types`` is an optional ``code -> {param: type}`` map declaring what
    an answer's ``params`` carry (types from :data:`PARAM_TYPES`). Names the
    template does not mention are added to the code's ``params`` in
    ``errors.json``; every declared name is typed under ``param_types``. Like
    ``remediation`` it may name an already-registered key.

    ``owner`` names the package responsible for the keys' *translations* (see
    :data:`_OWNER_REGISTRY`). Left unset it is inferred from the caller's
    top-level package and recorded only for keys nobody owns yet, so
    re-registering another package's key overrides its text without taking
    over its catalog obligation. Pass it explicitly to claim a key outright.
    An unclaimed override with a DIFFERENT text leaves the owner's
    translations behind the source; it is recorded (:func:`error_text_overrides`)
    and fails the pairing gate at emission — contribute the wording to the
    owner, or claim the key and translate it.

    ``language`` names the language these templates are WRITTEN in (``"en"``,
    ``"ru"``, …). It becomes the ``error_language`` of every response built
    from them — the label a client gates on before printing ``error``
    verbatim — so it is a statement about the strings in ``errors``, never
    about the locale of a request. Left unset, the keys carry whatever
    ``STAPEL_CORE["ERROR_REGISTRY_LANGUAGE"]`` says undeclared means, which
    defaults to "unknown" and keeps clients translating from
    ``localizable_error``+``params``.
    """
    claimed = owner or _infer_owner()
    for code, en in errors.items():
        if owner is not None:
            _TEXT_OVERRIDES.pop(code, None)
            continue
        current_owner = _OWNER_REGISTRY.get(code)
        if (
            current_owner
            and claimed
            and current_owner != claimed
            and code in _GLOBAL_REGISTRY
            and _GLOBAL_REGISTRY[code] != en
        ):
            _TEXT_OVERRIDES[code] = claimed
    _GLOBAL_REGISTRY.update(errors)
    if language is not None:
        for code in errors:
            _LANGUAGE_REGISTRY[code] = language
    if claimed:
        for code in errors:
            if owner is not None or code not in _OWNER_REGISTRY:
                _OWNER_REGISTRY[code] = claimed
    if param_types:
        validated = {}
        for code, declared in param_types.items():
            if code not in errors and code not in _GLOBAL_REGISTRY:
                raise ValueError(
                    f"param_types declared for unknown error key {code!r} "
                    f"(neither in the accompanying errors map nor registered)"
                )
            validated[code] = _validate_param_types(code, declared)
        for code, declared in validated.items():
            _PARAM_TYPE_REGISTRY.setdefault(code, {}).update(declared)
    if remediation:
        for code, hint in remediation.items():
            if code not in errors and code not in _GLOBAL_REGISTRY:
                raise ValueError(
                    f"remediation declared for unknown error key {code!r} "
                    f"(neither in the accompanying errors map nor registered)"
                )
            if hint not in REMEDIATION_VOCAB:
                raise ValueError(
                    f"invalid remediation {hint!r} for {code!r} — "
                    f"must be one of {sorted(REMEDIATION_VOCAB)}"
                )
        _REMEDIATION_REGISTRY.update(remediation)


# COMMON_ERRORS seeds the registry at import time (above), which bypasses
# `register_service_errors` — claim them for core explicitly so ownership does
# not depend on which module happens to import first.
_OWNER_REGISTRY.update({code: CORE_OWNER for code in COMMON_ERRORS})
_LANGUAGE_REGISTRY.update({code: CORE_TEMPLATE_LANGUAGE for code in COMMON_ERRORS})


def error_owners() -> Dict[str, str]:
    """``{code: owning package}`` for every key whose owner is known."""
    return dict(_OWNER_REGISTRY)


def error_param_types() -> Dict[str, Dict[str, str]]:
    """``{code: {param: type}}`` for every code that declared param types."""
    return {code: dict(types) for code, types in _PARAM_TYPE_REGISTRY.items()}


def error_text_overrides() -> Dict[str, str]:
    """``{code: overriding package}`` — unclaimed re-registrations of another
    package's key with a different en text (its owner's translations lag)."""
    return dict(_TEXT_OVERRIDES)


def error_languages() -> Dict[str, str]:
    """``{code: declared template language}`` for every key that declared one.

    A key absent here has no declaration; what it is labelled with then is
    ``STAPEL_CORE["ERROR_REGISTRY_LANGUAGE"]`` (see
    :func:`registry_language`). Useful as an inventory: the codes missing from
    this map are exactly the ones whose ``error`` string no client will print.
    """
    return dict(_LANGUAGE_REGISTRY)


def registry_language(code: str) -> str:
    """The language the registry template for *code* is written in.

    ``""`` means "unknown — do not show ``error`` to a user", which is what an
    unregistered key and an undeclared one both get by default. Never derived
    from the request: a template is a plain string that no locale changes.
    """
    configured = core_error_settings.ERROR_REGISTRY_LANGUAGE
    if configured == "":
        # Fail closed for everything, declarations included.
        return ""
    if code not in _GLOBAL_REGISTRY:
        # StapelErrorResponse renders the key itself as `error`; a key is not
        # a sentence in any language.
        return ""
    declared = _LANGUAGE_REGISTRY.get(code, _UNDECLARED)
    if declared is not _UNDECLARED:
        return declared
    return configured or ""


def error_owner(code: str) -> Optional[str]:
    """The package responsible for translating *code*, if anyone claimed it."""
    return _OWNER_REGISTRY.get(code)


def _params_of(en: str) -> list:
    """`{name}` interpolation slots in a template, de-duped, first-seen order."""
    import re

    seen = []
    for m in re.finditer(r"\{(\w+)\}", en):
        if m.group(1) not in seen:
            seen.append(m.group(1))
    return seen


def default_remediation(code: str, status: int, params: list) -> str:
    """Heuristic remediation for a key with no explicit declaration.

    Ported from the frontend ``gen-errors.mjs`` provisional heuristic so an
    undeclared key resolves identically on both sides. Keyed off HTTP status and
    the key's trailing name; explicit declarations always win over this.
    """
    import re

    name = ".".join(code.split(".")[2:])
    if re.search(r"verification|step_up|enrollment", name):
        return "verify"
    if any(p.startswith("retry_after") for p in params) or status in (422, 423, 429):
        return "wait_and_retry"
    if "sso_required" in name:
        return "reauthenticate"
    if status == 401:
        return "reauthenticate"
    if status == 500:
        return "contact_support"
    if status == 409:
        return "fix_input"
    if status == 404:
        return "retry" if "not_found" in name else "fix_input"
    if status == 403:
        return "retry"
    if status == 400:
        return (
            "retry"
            if re.search(
                r"expired|challenge|not_pending|qr_(expired|fulfilled|not_found)"
                r"|magic_link_invalid|code_required",
                name,
            )
            else "fix_input"
        )
    return "retry"


def build_error_registry() -> list:
    """Project the global error registry into the ``errors.json`` structure.

    Returns a list of ``{code, status, params, remediation, en, owner}`` dicts,
    sorted by ``code`` (byte-stable for a drift gate). ``status`` is parsed from
    the key (``error.<status>.<name>``), ``params`` from the ``en`` template
    followed by declared names the template does not mention, ``param_types``
    (present only when declared) types the declared params,
    ``remediation`` is the explicit declaration or :func:`default_remediation`,
    and ``owner`` is the package responsible for the key's *translations*
    (:data:`_OWNER_REGISTRY`; ``null`` when nobody claimed it).

    The registry stays instance-scoped — the set of codes this deployment can
    emit, the API-contract companion of schema.json. ``owner`` is the
    per-entry provenance that lets a consumer (and the pairing gate) find each
    code's catalogs without knowing the mount graph: the code is declared
    here, its ``translations/errors.<lang>.json`` live with its owner.
    """
    entries = []
    for code, en in _GLOBAL_REGISTRY.items():
        try:
            status = int(code.split(".")[1])
        except (IndexError, ValueError):
            continue  # not an `error.<status>.<name>` key — skip defensively
        params = _params_of(en)
        declared = _PARAM_TYPE_REGISTRY.get(code) or {}
        params += [p for p in declared if p not in params]
        remediation = _REMEDIATION_REGISTRY.get(code) or default_remediation(
            code, status, params
        )
        entry = {
            "code": code,
            "status": status,
            "params": params,
            "remediation": remediation,
            "en": en,
            "owner": _OWNER_REGISTRY.get(code),
        }
        if declared:
            entry["param_types"] = {p: declared[p] for p in sorted(declared)}
        entries.append(entry)
    entries.sort(key=lambda e: e["code"])
    return entries


# =============================================================================
# StapelError Dataclass & Serializer
# =============================================================================


def _current_error_language() -> str:
    """The active Django locale — the label for a *translated* ``error``.

    Correct for exactly one tier: the DRF/Django-``ValidationError`` fallback,
    whose message is ``str(detail)`` over messages DRF wraps in
    ``gettext_lazy``. Those really do render in whatever locale
    ``LocaleMiddleware``/``Accept-Language`` activated.

    It is **not** correct for a registry template — see
    :func:`registry_language`, and the module's language-registry section for
    why one default cannot serve both tiers.
    """
    from django.utils.translation import get_language

    return get_language() or ""


@dataclass
class StapelError:
    """
    Structured error returned by all Stapel API endpoints.

    Attributes:
        localizable_error: Translation key for client-side localization. Example: error.404.not_found
        error: Human-readable fallback/debug message — not reliably English,
            see error_language. Example: Requested resource not found
        params: Context values for template placeholders. Example: {"retry_after": 30}
        error_language: The language `error` is written in (e.g. 'en', 'ru'),
            or '' for "unknown". The client uses this to decide whether
            `error` is safe to show verbatim or whether it must translate
            from localizable_error+params instead. Example: en

    ``error_language`` is DERIVED BY THE CALLER, at the point the ``error``
    string is produced — :func:`registry_language` for a registry template,
    :func:`_current_error_language` for a message gettext rendered. It has no
    request-derived default on purpose: the field used to default to the
    active locale, which labelled every English registry sentence as the
    caller's language and turned a client's "safe to print" gate into the
    thing that printed it. A construction site that says nothing now says
    "unknown", and a client that cannot trust `error` translates the key.
    """

    localizable_error: str
    error: str
    params: Dict[str, Any] = field(default_factory=dict)
    error_language: str = ""


def plain_json(value):
    """*value* as plain JSON types, recursively.

    An error envelope's ``params`` carries what DRF and Django hand over:
    ``ErrorDetail`` (a ``str`` subclass), ``ReturnDict``/``ReturnList``, lazy
    translation strings, tuples. ``JSONRenderer`` copes with all of them;
    ``yaml.safe_dump`` (the schema view's YAML renderer) represents none, so
    an anonymous 401 on ``schema/`` answered 500. Plain types render under
    every renderer.
    """
    from django.utils.functional import Promise

    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (str, Promise)):
        return str(value)
    if isinstance(value, dict):
        return {str(k): plain_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [plain_json(v) for v in value]
    return str(value)


class StapelErrorSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = StapelError

    @property
    def data(self):
        # Plain dict, not DRF's ReturnDict: safe_dump represents neither.
        return plain_json(super().data)


# =============================================================================
# StapelResponse — required wrapper for all successful API responses
# =============================================================================


class StapelResponse(Response):
    """
    Required base class for all successful API responses in Stapel services.

    Enforces the DTO → Serializer → StapelResponse pattern and allows the static
    linter to flag bare Response() calls in view code.

    Accepts either serializer.data (a dict) or a serializer instance directly
    (auto-calls .data so the view stays one line):

        return StapelResponse(MySerializer(dto))          # preferred
        return StapelResponse(MySerializer(dto).data)     # also fine
        return StapelResponse(status=204)                 # empty response
    """

    def __init__(self, data=None, status=200, **kwargs):
        if hasattr(data, "data") and not isinstance(data, dict):
            data = data.data
        super().__init__(data=data, status=status, **kwargs)


# =============================================================================
# StapelErrorResponse Helper
# =============================================================================


def StapelErrorResponse(http_status, localizable_error, params=None):
    """
    Create a DRF Response with StapelError body.

    Error text is always looked up from the global registry.
    """
    if params is None:
        params = {}
    template = _GLOBAL_REGISTRY.get(localizable_error, localizable_error)
    try:
        error = template.format(**params)
    except (KeyError, IndexError):
        error = template

    data = StapelError(
        localizable_error=localizable_error,
        error=error,
        params=params,
        # The template's own language, not the request's. Nothing translated
        # this string on the way here.
        error_language=registry_language(localizable_error),
    )
    return Response(StapelErrorSerializer(data).data, status=http_status)


# =============================================================================
# Standard Error Helper Functions
# =============================================================================


def error_400_bad_request():
    return StapelErrorResponse(400, ERR_400_BAD_REQUEST)


def error_401_unauthorized():
    return StapelErrorResponse(401, ERR_401_UNAUTHORIZED)


def error_402_payment_required():
    return StapelErrorResponse(402, ERR_402_PAYMENT_REQUIRED)


def error_403_forbidden():
    return StapelErrorResponse(403, ERR_403_FORBIDDEN)


def error_404_not_found():
    return StapelErrorResponse(404, ERR_404_NOT_FOUND)


def error_405_method_not_allowed():
    return StapelErrorResponse(405, ERR_405_METHOD_NOT_ALLOWED)


def error_408_request_timeout():
    return StapelErrorResponse(408, ERR_408_REQUEST_TIMEOUT)


def error_409_conflict():
    return StapelErrorResponse(409, ERR_409_CONFLICT)


def error_410_gone():
    return StapelErrorResponse(410, ERR_410_GONE)


def error_413_payload_too_large():
    return StapelErrorResponse(413, ERR_413_PAYLOAD_TOO_LARGE)


def error_422_unprocessable_entity():
    return StapelErrorResponse(422, ERR_422_UNPROCESSABLE_ENTITY)


def error_423_locked():
    return StapelErrorResponse(423, ERR_423_LOCKED)


def error_429_too_many_requests():
    return StapelErrorResponse(429, ERR_429_TOO_MANY_REQUESTS)


def format_duration(seconds):
    """Format seconds as M:SS or H:MM:SS (for >= 3600s)."""
    seconds = int(seconds or 0)
    if seconds >= 3600:
        h, remainder = divmod(seconds, 3600)
        m, s = divmod(remainder, 60)
        return f"{h}:{m:02d}:{s:02d}"
    m, s = divmod(seconds, 60)
    return f"{m}:{s:02d}"


def error_429_rate_limit(retry_after):
    """Rate limit error with formatted retry_after display."""
    import math

    seconds = int(retry_after or 0)
    minutes = max(1, math.ceil(seconds / 60))
    return StapelErrorResponse(
        429,
        ERR_429_RATE_LIMIT,
        params={
            "retry_after": seconds,
            "retry_after_minutes": minutes,
            "retry_after_display": format_duration(retry_after),
        },
    )


def error_500_internal():
    return StapelErrorResponse(500, ERR_500_INTERNAL)


# =============================================================================
# StapelValidationError — raise from serializers, caught by exception handler
# =============================================================================


class _StapelErrorCode:
    """Carries an error_key/params pair as an ErrorDetail's ``.code``.

    DRF's ``Serializer.to_internal_value``/``run_validation`` catch a
    ``ValidationError`` raised from a field validator, a ``validate_<field>``
    method, or ``.validate()`` and re-raise a *new* ``ValidationError``
    wrapping the collected errors (once per field, again for the whole
    serializer, again in ``StapelDataclassSerializer.is_valid()``, and again
    for every layer of a nested serializer). Every one of those re-raises
    runs the detail through ``rest_framework.exceptions._get_error_details``,
    which unconditionally rebuilds a **plain** ``ErrorDetail(text, code)`` —
    so any params carried by an ``ErrorDetail`` *subclass*, or by any
    attribute other than ``.code``, are dropped at the very next collapse.
    ``.code`` is the one attribute ``_get_error_details`` forwards untouched
    at every level (``code = getattr(data, 'code', default_code)`` always
    prefers the existing code over the new default) — so a
    ``StapelValidationError`` packs its error_key/params into one of these
    and rides it as ``code`` instead of a plain string, surviving however
    many times DRF rewraps the exception before it reaches
    ``stapel_exception_handler``.
    """

    __slots__ = ("error_key", "params")

    def __init__(self, error_key: str, params: Dict[str, Any]):
        self.error_key = error_key
        self.params = params


class StapelValidationError(DRFValidationError):
    """
    Raise from serializer validators to produce StapelError responses.

    Usage:
        raise StapelValidationError(ERR_400_DISPLAY_NAME_EMOJI)
        raise StapelValidationError(ERR_400_RATE_LIMIT, params={'retry_after': 30})

    Survives DRF's own collapse of a serializer field validator,
    ``.validate()``, or a nested serializer's exception into a plain
    ``ValidationError(detail=<str>)`` — see :class:`_StapelErrorCode`. Raised
    directly from a view, ``stapel_exception_handler`` reads ``error_key``/
    ``error_params`` straight off the exception (Tier 1) and never needs to
    unpack ``.detail`` at all.
    """

    def __init__(self, error_key: str, params: Optional[Dict[str, Any]] = None):
        self.error_key = error_key
        self.error_params = dict(params or {})
        # Bypass DRFValidationError.__init__: it runs `detail` through
        # _get_error_details with a plain string code, discarding params on
        # the spot. Set .detail directly so the carrier rides from the very
        # first construction onward.
        carrier = _StapelErrorCode(self.error_key, self.error_params)
        self.detail = [DRFErrorDetail(str(error_key), carrier)]


class StapelServiceError(Exception):
    """
    Raise from service methods to produce StapelError responses of any HTTP status.

    The exception bubbles up through DRF views and is caught by stapel_exception_handler,
    which converts it to StapelErrorResponse(http_status, error_key, params).

    Usage:
        raise StapelServiceError(429, ERR_429_RATE_LIMIT, params={'retry_after': 60})
        raise StapelServiceError(404, ERR_404_USER_FOR_RESET)
        raise StapelServiceError(422, ERR_422_BLOCKED, params={'retry_after_minutes': 5})
    """

    #: Headers of the answer; a subclass sets them.
    response_headers: Dict[str, str] = {}

    def __init__(
        self, http_status: int, error_key: str, params: Optional[Dict[str, Any]] = None
    ):
        self.http_status = http_status
        self.error_key = error_key
        self.error_params = params or {}
        super().__init__(error_key)


def _drf_code_to_error_key(code: str) -> str:
    """Map DRF error code to a localizable field error key."""
    mapped = f"error.400.field.{code}"
    if mapped in _GLOBAL_REGISTRY:
        return mapped
    return ERR_400_VALIDATION_ERROR


def _registered_key(value) -> Optional[str]:
    """If the value (or its string form) is a registered error key, return it."""
    s = str(value) if value is not None else None
    if s and s in _GLOBAL_REGISTRY:
        return s
    return None


#: DRF/Django error code -> the field attribute that carries its limit.
#: A catalog consumer (frontend i18n) needs the actual number to render
#: "no more than {max_length} characters" — DRF's ErrorDetail carries only
#: ``.code`` (e.g. 'max_length'), never the limit itself; that lives on the
#: field that raised it (``serializer.fields[field_name].max_length``).
_FIELD_LIMIT_ATTRS = {
    "max_length": "max_length",
    "min_length": "min_length",
    "max_value": "max_value",
    "min_value": "min_value",
    "max_digits": "max_digits",
    "max_decimal_places": "decimal_places",
    "max_whole_digits": "max_whole_digits",
}


def _field_limit_params(serializer, field_name: str, code: Optional[str]) -> Dict[str, Any]:
    """``{attr: value}`` for the limit *code* names, read off the field itself.

    Empty when there is no serializer to introspect (a plain
    ``rest_framework.serializers.Serializer`` that never attached itself —
    see :class:`StapelDataclassSerializer.is_valid`), the code names no known
    limit, or the field does not carry that attribute (e.g. no ``max_length``
    was declared, so DRF could not have raised this code for it anyway).
    """
    if serializer is None or not code:
        return {}
    attr = _FIELD_LIMIT_ATTRS.get(code)
    if not attr:
        return {}
    try:
        target_field = serializer.fields[field_name]
    except (KeyError, AttributeError, TypeError):
        return {}
    value = getattr(target_field, attr, None)
    if value is None:
        return {}
    return {attr: value}


def _carrier_of(detail) -> Optional[_StapelErrorCode]:
    """The :class:`_StapelErrorCode` riding as *detail*'s ``.code``, if any."""
    code = getattr(detail, "code", None)
    return code if isinstance(code, _StapelErrorCode) else None


def _first_leaf(detail):
    """Descend into a nested error-detail tree and return its first leaf.

    A ``StapelValidationError`` raised inside a field validator, a
    ``validate_<field>`` method, ``.validate()``, or a nested serializer
    always ends up as a plain string/``ErrorDetail`` *somewhere* inside
    ``detail`` — wrapped in a list (field/non-field collection), a dict
    (per-field errors), or a dict-of-dicts (a nested serializer's own
    ``non_field_errors``/field errors under the parent's field name). This
    finds that leaf regardless of how many layers deep it landed, so its
    carrier (see :func:`_carrier_of`) can be recovered.
    """
    if isinstance(detail, dict):
        for key, value in detail.items():
            if key == "non_field_errors":
                continue
            return _first_leaf(value)
        non_field = detail.get("non_field_errors")
        return _first_leaf(non_field) if non_field else None
    if isinstance(detail, list):
        return _first_leaf(detail[0]) if detail else None
    return detail


def _extract_first_field_error(detail, serializer=None):
    """
    Extract the first field error from DRF ValidationError detail.

    Returns (error_key, params, fallback_message).
    - For field errors: error_key='error.400.field.required', params={'field': 'code'}
      plus any limit the error code names (params={'field': 'code', 'max_length': 5}
      for a max_length error) — read off *serializer*'s field when given (see
      :func:`_field_limit_params`).
    - For non-field: error_key='error.400.validation_error', params={}
    - If the detail string itself is a registered error key (e.g. an
      StapelValidationError raised inside validate_<field>), it is preserved.
    - If the leaf carries a :class:`_StapelErrorCode` (a StapelValidationError
      that passed through DRF's own collapse — field validator, .validate(),
      or a nested serializer), its original error_key/params are restored
      verbatim rather than falling back to the DRF-code-based mapping.
    """
    from rest_framework.exceptions import ErrorDetail

    # Simple string or ErrorDetail
    if isinstance(detail, (str, ErrorDetail)):
        carrier = _carrier_of(detail)
        if carrier is not None:
            return carrier.error_key, dict(carrier.params), str(detail)
        key = _registered_key(detail)
        if key:
            return key, {}, str(detail)
        code = getattr(detail, "code", None)
        if code and code != "invalid":
            key = _drf_code_to_error_key(code)
            if key != ERR_400_VALIDATION_ERROR:
                return key, {}, str(detail)
        return ERR_400_VALIDATION_ERROR, {}, str(detail)

    # List — non-field errors, take first
    if isinstance(detail, list) and detail:
        first = detail[0]
        carrier = _carrier_of(first)
        if carrier is not None:
            return carrier.error_key, dict(carrier.params), str(first)
        key = _registered_key(first)
        if key:
            return key, {}, str(first)
        code = getattr(first, "code", None)
        if code:
            key = _drf_code_to_error_key(code)
            if key != ERR_400_VALIDATION_ERROR:
                return key, {}, str(first)
        return ERR_400_VALIDATION_ERROR, {}, str(first)

    # Dict — field-level errors, take first field's first error
    if isinstance(detail, dict):
        for field_name, errors in detail.items():
            if field_name == "non_field_errors":
                continue
            first_err = _first_leaf(errors)
            if first_err is None:
                continue
            carrier = _carrier_of(first_err)
            if carrier is not None:
                params = {"field": field_name, **carrier.params}
                return carrier.error_key, params, str(first_err)
            key = _registered_key(first_err)
            if key:
                return key, {"field": field_name}, str(first_err)
            code = getattr(first_err, "code", None) or "invalid"
            error_key = _drf_code_to_error_key(code)
            params = {"field": field_name}
            params.update(_field_limit_params(serializer, field_name, code))
            return error_key, params, str(first_err)

        # Only non_field_errors
        non_field = detail.get("non_field_errors", [])
        if non_field:
            first = _first_leaf(non_field)
            carrier = _carrier_of(first)
            if carrier is not None:
                return carrier.error_key, dict(carrier.params), str(first)
            key = _registered_key(first)
            if key:
                return key, {}, str(first)
            return ERR_400_VALIDATION_ERROR, {}, str(first)

    return ERR_400_VALIDATION_ERROR, {}, "Validation error"


#: HTTP status -> the registered key an exception carrying that status is
#: dressed in when it never passed through :func:`StapelErrorResponse`.
#:
#: These are the exceptions no view raises: DRF's authenticators raise
#: ``NotAuthenticated``/``AuthenticationFailed``, its permission classes raise
#: ``PermissionDenied``, its dispatch raises ``MethodNotAllowed``/
#: ``NotAcceptable``/``UnsupportedMediaType``, its throttles raise
#: ``Throttled``, and ``get_object_or_404`` raises Django's ``Http404``. All of
#: them used to reach DRF's own ``exception_handler`` and answer its bare
#: ``{"detail": "..."}``, so every service on this handler returned two
#: different error shapes depending on which layer refused the request.
#:
#: Every value here is a key :data:`COMMON_ERRORS` already registers, so no
#: code appears in a response that ``build_error_registry`` cannot name. A
#: status with no entry (a host's own 503, say) keeps DRF's shape rather than
#: being given an invented key — :class:`StapelServiceError` is the way to
#: raise an enveloped error on an arbitrary status.
_DRF_STATUS_ERROR_KEYS: Dict[int, str] = {
    400: ERR_400_BAD_REQUEST,
    401: ERR_401_UNAUTHORIZED,
    402: ERR_402_PAYMENT_REQUIRED,
    403: ERR_403_FORBIDDEN,
    404: ERR_404_NOT_FOUND,
    405: ERR_405_METHOD_NOT_ALLOWED,
    406: ERR_406_NOT_ACCEPTABLE,
    408: ERR_408_REQUEST_TIMEOUT,
    409: ERR_409_CONFLICT,
    410: ERR_410_GONE,
    413: ERR_413_PAYLOAD_TOO_LARGE,
    415: ERR_415_UNSUPPORTED_MEDIA_TYPE,
    422: ERR_422_UNPROCESSABLE_ENTITY,
    423: ERR_423_LOCKED,
    429: ERR_429_TOO_MANY_REQUESTS,
    500: ERR_500_INTERNAL,
}


def _drf_exception_error_key(exc, status_code: int) -> Optional[str]:
    """The registered key for a DRF-handled *exc* answered with *status_code*.

    An ``APIException`` subclass may name its own key by setting
    ``default_code`` to a registered code — this is how
    ``api.permissions.MandateUnavailable`` (503, ``default_code =
    "error.503.mandate_unavailable"``) reaches its own registered text instead
    of the generic key for its status, and how a host's subclass opts in
    without touching this table. Failing that, the status decides
    (:data:`_DRF_STATUS_ERROR_KEYS`); failing that, ``None`` — leave DRF's
    response alone.

    *status_code* comes from the response DRF built, never from the class:
    ``APIView.handle_exception`` downgrades a ``NotAuthenticated`` to 403 on
    the exception instance when no authenticator offers a ``WWW-Authenticate``
    challenge, and that verdict must survive into the envelope.
    """
    detail = getattr(exc, "detail", None)
    for candidate in (
        getattr(detail, "code", None),
        getattr(exc, "default_code", None),
        detail,
    ):
        key = _registered_key(candidate)
        if key:
            return key
    return _DRF_STATUS_ERROR_KEYS.get(status_code)


def _envelope_drf_response(response, exc):
    """Rewrite a DRF-built error *response*'s body into the fleet envelope.

    The response object itself is kept and only its ``.data`` is replaced, so
    the status DRF decided and **every header DRF set** survive by
    construction — ``WWW-Authenticate`` on a 401 (without it a client cannot
    tell how to authenticate) and ``Retry-After`` on a 429, plus anything a
    future DRF adds. The original body rides on as ``params["detail"]``, the
    same place the ValidationError tiers put DRF's own detail, so nothing the
    old shape carried is lost.
    """
    key = _drf_exception_error_key(exc, response.status_code)
    if key is None:
        return response

    params: Dict[str, Any] = {}
    original = response.data
    if isinstance(original, dict) and set(original) == {"detail"}:
        params["detail"] = original["detail"]
    elif original is not None:
        params["detail"] = original
    wait = getattr(exc, "wait", None)
    if wait:
        # Retry-After is a header a browser fetch wrapper rarely surfaces; the
        # same number in params is what a countdown UI can render. Truncated
        # exactly as DRF truncates the header ('%d' % wait) so the two halves
        # of one response never disagree.
        params["retry_after"] = int(wait)

    response.data = StapelErrorResponse(response.status_code, key, params).data
    return response


def stapel_exception_handler(exc, context):
    """
    DRF exception handler — converts all validation errors to StapelError format.

    Five tiers:
    0. StapelServiceError — any HTTP status, raised from service layer
    1. StapelValidationError — business logic, has explicit error key
    2. DRF field errors — mapped via DRF error code to error.400.field.{code}
    3. Legacy/fallback — wrapped as error.400.validation_error with original message
    4. Everything DRF's own handler answers — the auth/permission/routing/
       throttling exceptions no view raises — re-dressed in the same envelope
       (:func:`_envelope_drf_response`), keeping DRF's status and headers.
       An exception DRF does not handle still returns ``None``.
    """
    from django.core.exceptions import ValidationError as DjangoValidationError
    from rest_framework.views import exception_handler

    # Tier 0: StapelServiceError — any HTTP status, raised from service layer
    if isinstance(exc, StapelServiceError):
        response = StapelErrorResponse(exc.http_status, exc.error_key, exc.error_params)
        for name, value in exc.response_headers.items():
            response[name] = value
        return response

    # Tier 1: StapelValidationError — specific business error key
    if isinstance(exc, StapelValidationError):
        return StapelErrorResponse(400, exc.error_key, exc.error_params)

    # Django model ValidationError — normalize to list/dict, then handle as DRF
    if isinstance(exc, DjangoValidationError):
        if hasattr(exc, "message_dict"):
            detail = exc.message_dict
        elif hasattr(exc, "messages"):
            detail = exc.messages
        else:
            detail = [exc.message]
        error_key, params, fallback = _extract_first_field_error(detail)
        params["detail"] = detail
        data = StapelError(
            localizable_error=error_key,
            error=fallback,
            params=params,
            # str(detail) over gettext_lazy messages: this tier really is
            # rendered in the request's active locale.
            error_language=_current_error_language(),
        )
        return Response(StapelErrorSerializer(data).data, status=400)

    # Tier 2 & 3: DRF ValidationError — field errors or legacy raises
    if isinstance(exc, DRFValidationError):
        # StapelDataclassSerializer.is_valid() attaches itself so limit
        # attributes (max_length, …) can be read off the field that raised —
        # a plain rest_framework.serializers.Serializer that never attached
        # one degrades to the field-name-only params exactly as before.
        serializer = getattr(exc, "stapel_serializer", None)
        error_key, params, fallback = _extract_first_field_error(exc.detail, serializer=serializer)
        params["detail"] = exc.detail
        data = StapelError(
            localizable_error=error_key,
            error=fallback,
            params=params,
            error_language=_current_error_language(),
        )
        return Response(StapelErrorSerializer(data).data, status=400)

    # Tier 4: DRF's own handler decides status, headers and rollback for
    # everything else it knows (Http404 and Django's PermissionDenied
    # included); we only re-dress the body it produced.
    response = exception_handler(exc, context)
    if response is None:
        return None
    return _envelope_drf_response(response, exc)


# =============================================================================
# ErrorKeysView
# =============================================================================


def __getattr__(name):
    # Loaded at first use: a module that DRF imports while it builds APIView
    # imports this one.
    if name != "ErrorKeysView":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from .error_keys_view import ErrorKeysView

    globals()[name] = ErrorKeysView
    return ErrorKeysView


def __dir__():
    return sorted({*globals(), "ErrorKeysView"})


#: What ``import *`` gives; a literal list, so a type checker reads it too.
__all__ = [
    "Any",
    "AppSettings",
    "COMMON_ERRORS",
    "CORE_OWNER",
    "CORE_TEMPLATE_LANGUAGE",
    "DRFErrorDetail",
    "DRFValidationError",
    "Dict",
    "ERR_400_BAD_REQUEST",
    "ERR_400_EXPECTED_ACCOUNT_INVALID",
    "ERR_400_EXPECTED_LIST",
    "ERR_400_INVALID_AD_ID",
    "ERR_400_TOO_MANY_IDS",
    "ERR_400_VALIDATION_ERROR",
    "ERR_401_UNAUTHORIZED",
    "ERR_402_PAYMENT_REQUIRED",
    "ERR_403_DELEGATION_SCOPE",
    "ERR_403_FORBIDDEN",
    "ERR_404_AD_NOT_FOUND",
    "ERR_404_NOT_FOUND",
    "ERR_405_METHOD_NOT_ALLOWED",
    "ERR_406_NOT_ACCEPTABLE",
    "ERR_408_REQUEST_TIMEOUT",
    "ERR_409_ACCOUNT_MISMATCH",
    "ERR_409_CONFLICT",
    "ERR_410_GONE",
    "ERR_413_PAYLOAD_TOO_LARGE",
    "ERR_415_UNSUPPORTED_MEDIA_TYPE",
    "ERR_422_UNPROCESSABLE_ENTITY",
    "ERR_423_LOCKED",
    "ERR_429_RATE_LIMIT",
    "ERR_429_TOO_MANY_REQUESTS",
    "ERR_500_INTERNAL",
    "ERR_503_MANDATE_UNAVAILABLE",
    "ErrorKeysView",
    "IsServiceRequest",
    "IsStaffUser",
    "Optional",
    "PARAM_TYPES",
    "REMEDIATION_VOCAB",
    "RETRY_PARAM_TYPES",
    "Response",
    "StapelDataclassSerializer",
    "StapelError",
    "StapelErrorResponse",
    "StapelErrorSerializer",
    "StapelResponse",
    "StapelServiceError",
    "StapelValidationError",
    "build_error_registry",
    "core_error_settings",
    "dataclass",
    "default_remediation",
    "error_400_bad_request",
    "error_401_unauthorized",
    "error_402_payment_required",
    "error_403_forbidden",
    "error_404_not_found",
    "error_405_method_not_allowed",
    "error_408_request_timeout",
    "error_409_conflict",
    "error_410_gone",
    "error_413_payload_too_large",
    "error_422_unprocessable_entity",
    "error_423_locked",
    "error_429_rate_limit",
    "error_429_too_many_requests",
    "error_500_internal",
    "error_languages",
    "error_owner",
    "error_owners",
    "error_param_types",
    "error_text_overrides",
    "field",
    "format_duration",
    "plain_json",
    "register_service_errors",
    "registry_language",
    "stapel_exception_handler",
]
