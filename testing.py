"""
Test configuration helpers for standalone stapel-* packages.

Usage in conftest.py:
    from stapel_core.testing import configure_django
    configure_django(
        installed_apps=[
            'stapel_auth',
            'stapel_auth.migrations',
        ],
    )
"""
from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import django
from django.conf import settings


BASE_INSTALLED_APPS = [
    'django.contrib.contenttypes',
    'django.contrib.auth',
    'rest_framework',
]

BASE_MIDDLEWARE = [
    'django.middleware.common.CommonMiddleware',
]

BASE_REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'stapel_core.django.jwt.authentication.JWTCookieAuthentication',
    ],
    # Empty by default — avoid IsAuthenticated/IsServiceRequest blocking tests with 403
    'DEFAULT_PERMISSION_CLASSES': [],
    'EXCEPTION_HANDLER': 'stapel_core.django.api.errors.stapel_exception_handler',
    # The deployment default (stapel_core.django.settings), because
    # drf-spectacular resolves the base schema class when @extend_schema is
    # APPLIED — at import time. A harness that leaves this unset bakes DRF's
    # own AutoSchema into every decorated view, and a schema assertion then
    # tests a class no service runs.
    'DEFAULT_SCHEMA_CLASS': 'stapel_core.django.openapi.schemas.PermissionAwareAutoSchema',
}


def test_database() -> dict:
    """SQLite in memory, or the server ``STAPEL_TEST_DATABASE_URL`` names.

    Concurrency cannot be tested on ``:memory:`` — every connection gets its
    own database, so two writers never meet. A suite that needs the real
    interleaving (the first-contact INSERT race) points this at a
    Postgres and marks its test to skip without one; everything else keeps
    the fast in-process default. Env-gated rather than a settings knob so
    that one CI job, and no source change, decides.
    """
    url = os.environ.get("STAPEL_TEST_DATABASE_URL", "")
    if not url:
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}

    from urllib.parse import unquote, urlparse

    parsed = urlparse(url)
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": (parsed.path or "/postgres").lstrip("/"),
        "USER": unquote(parsed.username or "postgres"),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": parsed.hostname or "127.0.0.1",
        "PORT": str(parsed.port or 5432),
    }


def configure_django(
    *,
    installed_apps: list[str],
    extra_settings: dict | None = None,
    middleware: list[str] | None = None,
    rest_framework: dict | None = None,
) -> None:
    """Configure Django for in-process package tests with SQLite.

    Call once from conftest.py before any imports that trigger Django setup.
    Safe to call multiple times — subsequent calls are no-ops if already configured.
    """
    if settings.configured:
        if not django.conf._wrapped:  # type: ignore[attr-defined]
            django.setup()
        return

    all_apps = BASE_INSTALLED_APPS + installed_apps

    settings.configure(
        SECRET_KEY='test-secret-key-not-for-production',
        DATABASES={'default': test_database()},
        INSTALLED_APPS=all_apps,
        MIDDLEWARE=middleware if middleware is not None else BASE_MIDDLEWARE,
        ROOT_URLCONF='',
        ALLOWED_HOSTS=['*'],
        USE_TZ=True,
        REST_FRAMEWORK=rest_framework if rest_framework is not None else BASE_REST_FRAMEWORK,
        STAPEL_AUTH={
            'JWT_SECRET': 'test-jwt-secret',
            'JWT_ALGORITHM': 'HS256',
            'ACCESS_TOKEN_LIFETIME_SECONDS': 900,
            'REFRESH_TOKEN_LIFETIME_SECONDS': 604800,
        },
        **(extra_settings or {}),
    )
    django.setup()


# ---------------------------------------------------------------------------
# Walking a repo's OWN sources
# ---------------------------------------------------------------------------
#
# Three separate incidents in one day, all the same shape: a test that wanted
# "our package's Python files" implemented it as "every *.py under the repo
# root, minus a hand-written list of directory names". That list is an
# open-world enumeration of a closed-world question, and it goes stale the
# moment someone names a virtualenv something nobody listed — `env/`,
# `.direnv/python-3.12/`, a colleague's `venv312/`. The rule then reports an
# INSTALLED SIBLING LIBRARY's file as this repo's violation. A gate that
# accuses the wrong file is worse than no gate: the reader spends an
# afternoon chasing a defect that is not in their code.
#
# So foreignness is decided by MARKER, never by name:
#
#   * a virtualenv is a directory containing ``pyvenv.cfg`` — that is the
#     file that DEFINES a venv, whatever it is called;
#   * a tree with a ``site-packages`` component is installed or vendored code
#     even without a cfg;
#   * ``build/``/``dist/`` are excluded ONLY when they carry packaging
#     markers. A source directory legitimately named ``build`` must not be
#     silently skipped — that is the same stale-list disease, inverted.
#
# Walking the package's ``__path__`` instead is not sufficient on its own:
# stapel repos are flat (the repo root IS the package directory), so an
# in-repo ``.venv`` and a ``build/lib/<pkg>/`` tree sit INSIDE the package
# path. Marker-based foreignness is required either way.

#: Directories that are never a repo's own sources, under any layout.
_ALWAYS_FOREIGN = frozenset({"__pycache__", ".git", "node_modules", ".tox", ".mypy_cache"})

#: The file that defines a virtualenv, whatever the directory is called.
_VENV_MARKER = "pyvenv.cfg"


def _packaging_output_roots(root: Path) -> set[Path]:
    """``build``/``dist`` directories that really are packaging output.

    Checked by marker, not by name: ``build/lib/<pkg>/`` is the setuptools
    layout, and an ``*.egg-info``/``*.dist-info`` inside is the installed
    metadata. A ``build/`` directory holding hand-written sources — some
    repos really do have one — carries neither and stays included.
    """
    roots: set[Path] = set()
    for name in ("build", "dist"):
        candidate = root / name
        if not candidate.is_dir():
            continue
        looks_packaged = (candidate / "lib").is_dir() or any(
            child.name.endswith((".egg-info", ".dist-info"))
            for child in candidate.iterdir()
        )
        if looks_packaged:
            roots.add(candidate)
    return roots


def find_venv_roots(root: Path) -> set[Path]:
    """Virtualenv directories under *root*, found by ``pyvenv.cfg``."""
    return {cfg.parent for cfg in Path(root).rglob(_VENV_MARKER)}


def is_foreign_source(
    path: Path,
    root: Path,
    venv_roots: set[Path] | None = None,
    packaging_roots: set[Path] | None = None,
) -> bool:
    """Is *path* something other than *root*'s own source?

    Exposed separately from :func:`iter_own_sources` on purpose, and this is
    the lesson the prototype paid for: in CI there is no in-repo virtualenv,
    so a test that only walked the real tree would pass vacuously and the
    exclusion would rot exactly where it matters. Being a pure predicate, it
    is assertable on synthetic paths that no checkout has to contain.

    *venv_roots* and *packaging_roots* may be passed to avoid rescanning in a
    loop; when omitted they are discovered from *root*.
    """
    path, root = Path(path), Path(root)
    if venv_roots is None:
        venv_roots = find_venv_roots(root)
    if packaging_roots is None:
        packaging_roots = _packaging_output_roots(root)

    parts = set(path.parts)
    if parts & _ALWAYS_FOREIGN:
        return True
    if "site-packages" in parts:
        return True  # installed or vendored, with or without a pyvenv.cfg
    parents = set(path.parents)
    if any(venv in parents or venv == path for venv in venv_roots):
        return True
    if any(pkg in parents or pkg == path for pkg in packaging_roots):
        return True
    return False


def iter_own_sources(root: Path, suffix: str = ".py") -> Iterator[Path]:
    """Yield *root*'s own source files, sorted, foreign trees excluded.

    The one walk every gate in the fleet should use::

        from stapel_core.testing import iter_own_sources

        for path in iter_own_sources(REPO_ROOT):
            ...

    Deleting a local skip-list in favour of this call is the point: the list
    is what goes stale, and every copy of it goes stale independently.
    """
    root = Path(root)
    venv_roots = find_venv_roots(root)
    packaging_roots = _packaging_output_roots(root)
    for path in sorted(root.rglob(f"*{suffix}")):
        if is_foreign_source(path, root, venv_roots, packaging_roots):
            continue
        yield path


# ---------------------------------------------------------------------------
# The contract mount: a contract nothing drives is a contract nothing checks
# ---------------------------------------------------------------------------

#: Concrete values tried for each ``{param}`` of a declared path. Resolution
#: cares about the SHAPE of a segment, and the fleet's urlconfs use several
#: converters, so a path counts as reachable if ANY shape resolves: the
#: question is whether the mount exists, not whether a particular id does.
#:
#: A single uuid was the first cut and it reported false positives on
#: integer-keyed paths.
PATH_PARAM_CANDIDATES = (
    "00000000-0000-4000-8000-000000000000",
    "1",
    "a-slug",
)


def declared_paths(schema: dict) -> list:
    """Every path key in a committed OpenAPI document, sorted."""
    return sorted(schema.get("paths", {}))


def unresolved_declared_paths(schema: dict, urlconf=None) -> list:
    """Declared paths that do not resolve under *urlconf* (default: active)."""
    from django.urls import Resolver404, resolve

    import re as _re

    unresolved = []
    for path in declared_paths(schema):
        for value in PATH_PARAM_CANDIDATES:
            try:
                resolve(_re.sub(r"\{[^}]+\}", value, path), urlconf=urlconf)
                break
            except Resolver404:
                continue
        else:
            unresolved.append(path)
    return unresolved


def assert_declared_paths_resolve(schema: dict, urlconf=None) -> None:
    """Every path the committed document declares must resolve HERE.

    THE DEFECT THIS NAMES. Five of the first eight libraries swept had a test
    urlconf pointing somewhere their own ``docs/schema.json`` does not
    describe: one mounted a different prefix AND one segment short, one
    mounted the paths bare, one mounted less than the emission did, one
    skipped both the host's segment and the module's own, and one mounted a
    DOUBLED prefix. In every case the committed contract was never driven by
    anything, and the suite was green throughout.

    It is the same family as a gate nobody asks. Every recipe can be written,
    the run can be green, and not one request went where the contract says it
    goes — because when the mount is wrong, every operation is equally and
    silently unreachable, which no per-operation check can see.

    A library whose DEPLOYED prefix differs from its contract prefix keeps
    both: pass the contract urlconf here, and pin the deployed one in its own
    test. `stapel-workspaces` is the proof case — its suite mounts
    ``workspaces/api/workspaces/`` because that is one host's real prefix, and
    a separate test pins it deliberately. Two mounts answering two different
    questions is fine. Neither being asked about the contract is not.
    """
    unresolved = unresolved_declared_paths(schema, urlconf=urlconf)
    assert not unresolved, (
        "a contract nothing drives is a contract nothing checks: these paths "
        "are declared in the committed schema and do not resolve under this "
        "suite's urlconf, so nothing here can be exercising them. The MOUNT "
        "is wrong, not the recipes — fix the urlconf this test declares, or "
        "the emission it is meant to mirror:\n  " + "\n  ".join(unresolved)
    )


def _handler_package(handler) -> str:
    target = getattr(handler, "__func__", handler)
    target = getattr(target, "func", target)  # functools.partial
    return (getattr(target, "__module__", None) or "").split(".")[0]


def _shipped_emit_facts(package: str) -> set[str]:
    from importlib.util import find_spec

    spec = find_spec(package)
    if spec is None or not spec.submodule_search_locations:
        return set()
    facts: set[str] = set()
    for location in spec.submodule_search_locations:
        facts.update(p.stem for p in (Path(location) / "schemas" / "emits").glob("*.json"))
    return facts


def assert_module_registers_only_own_emit_schemas(package: str, registry=None) -> None:
    """*package* writes schemas only for the facts it emits.

    Call it from a library's suite once Django is set up (the subscriptions
    exist after ``ready()``):

        def test_fact_schemas_are_ours():
            assert_module_registers_only_own_emit_schemas("stapel_orders")

    Fails when *package*

    - passes ``on_action(name, schema=...)`` for a fact it does not ship in its
      own ``schemas/emits/`` — a copy of another module's contract. Core keeps
      that copy per subscription, so it can no longer refuse the owner's
      emits, but it still parks every delivery the owner's next field change
      makes it refuse. Read the owner's fields defensively in the handler
      instead;
    - declares an emit schema for a fact another package also declares
      (``stapel_core.comm.E011`` / ``W011``): one fact, one emitter. A module
      with its own variant of a fact names it under its own prefix
      (``orders.payment.completed``, not ``payment.completed``).

    What it cannot see: a foreign fact the package EMITS without declaring
    it. Walk the package's emit paths and compare the names against its
    ``schemas/emits/`` for that (stapel-orders' ``tests/test_fact_schemas.py``
    is the pattern).
    """
    from stapel_core.comm.registry import action_registry

    registry = registry or action_registry
    own = _shipped_emit_facts(package)
    declarations = registry.emit_declarations()
    own |= {fact for fact, owners in declarations.items() if package in owners}

    problems = []
    for fact, entries in sorted(registry.consumer_schemas().items()):
        if fact in own:
            continue
        for handler, _schema in entries:
            if _handler_package(handler) == package:
                problems.append(
                    f"{package} subscribes to {fact!r} with schema= ({handler!r}), "
                    f"but {fact!r} is not in {package}'s schemas/emits/: that is "
                    "a copy of another module's contract"
                )
    for fact in sorted(own):
        others = sorted(set(declarations.get(fact, {})) - {package})
        if others:
            problems.append(
                f"{fact!r} is declared as an emit schema by {package} and by "
                f"{', '.join(others)}: one fact has one emitter"
            )
    assert not problems, "\n  ".join(["fact schema ownership:"] + problems)


# ---------------------------------------------------------------------------
# The emit gate — a guard that can actually fire under tests
# ---------------------------------------------------------------------------
#
# ``emit()`` outside ``transaction.atomic()`` writes an outbox row detached
# from the mutation it describes: a crash in between leaves the world changed
# and the event unsent, forever. ``STAPEL_COMM["EMIT_OUTSIDE_ATOMIC"] =
# "error"`` was supposed to be how a library gated on that in CI.
#
# It could never fire there. The switch only runs with the outbox on, and
# pytest-django wraps every database test in a transaction, so
# ``connection.in_atomic_block`` is True from the first line of every test
# body — a gate that cannot start, green in thirty libraries' suites and
# proving nothing about any of them. (One consumer library noticed and
# re-implemented depth tracking in its own conftest; this is that mechanism,
# moved to where every library can have it.)
#
# What the gate really asks is whether the code under test opened a
# transaction of ITS OWN. That is measurable inside the test transaction, as
# depth against the baseline the test started at — see
# ``stapel_core.comm.atomic``.
#
# Turn it on for a whole suite by importing the fixture into conftest.py:
#
#     from stapel_core.testing import (  # noqa: F401
#         emit_outside_atomic_gate,
#     )
#
# It is autouse, so the import is the whole installation. A test that means
# to emit at baseline depth (one that exercises the guard itself, or a
# service-shaped test with no transaction to speak of) asks for the
# ``emit_outside_atomic_allowed`` fixture and gets the production semantics
# back for its duration.

try:  # pytest is a test-time dependency; stapel_core.testing is importable without it
    import pytest as _pytest
except ModuleNotFoundError:  # pragma: no cover
    _pytest = None


#: Fixtures that open pytest-django's test transaction. The gate must record
#: its baseline AFTER whichever of them the test uses, or the baseline is 0,
#: every emit looks nested, and the gate is inert again — the exact failure
#: this replaces.
_DB_FIXTURES = (
    "_django_db_helper",
    "transactional_db",
    "django_db_reset_sequences",
    "db",
)


class _EmitGate:
    """Handle for the armed gate — the opt-out fixture disarms it."""

    def __init__(self) -> None:
        self.aliases: list[str] = []

    def arm(self) -> None:
        from django.db import connections

        from stapel_core.comm.atomic import set_baseline

        for alias in connections:
            set_baseline(connections[alias])
            self.aliases.append(alias)

    def disarm(self) -> None:
        from stapel_core.comm.atomic import clear_baseline

        for alias in self.aliases:
            clear_baseline(alias)
        self.aliases = []


if _pytest is not None:

    @_pytest.fixture(autouse=True)
    def emit_outside_atomic_gate(request) -> Iterator["_EmitGate"]:
        """Make ``emit()`` outside an atomic block an ERROR in this suite.

        Records the atomic depth each test starts at; an ``emit()`` at that
        same depth opened no transaction of its own and raises
        ``EmitOutsideAtomicError``, whatever mode production is configured
        for. Yields the gate, so a fixture can disarm it.
        """
        for name in _DB_FIXTURES:
            if name in request.fixturenames:
                request.getfixturevalue(name)
                break

        gate = _EmitGate()
        gate.arm()
        try:
            yield gate
        finally:
            gate.disarm()

    @_pytest.fixture
    def emit_outside_atomic_allowed(emit_outside_atomic_gate) -> Iterator[None]:
        """Opt one test out of the gate: back to production semantics.

        For the tests that exercise the guard itself — warn mode, allow mode,
        the on_commit case — and for a test that genuinely has no transaction
        to be inside.
        """
        emit_outside_atomic_gate.disarm()
        yield


# ---------------------------------------------------------------------------
# The CDN untracked-write gate
# ---------------------------------------------------------------------------
#
# ``QuerySet.update()`` / ``bulk_update()`` of a CdnRef* field writes refs with
# no claim (stapel_core.django.cdn.claims). Production refuses that unless a
# deployment set ``STAPEL_CDN_CLAIMS["UNTRACKED_WRITE"] = "warn"``; a suite
# must refuse it whatever the settings say, or the guard is armed everywhere
# except where the write path is exercised. Import into conftest.py:
#
#     from stapel_core.testing import cdn_untracked_write_gate  # noqa: F401
#
# Autouse: the import is the installation.

if _pytest is not None:

    @_pytest.fixture(autouse=True)
    def cdn_untracked_write_gate() -> Iterator[None]:
        """Make an untracked write of a CDN ref field raise in this suite."""
        from stapel_core.django.cdn.claims import force_untracked_write_mode

        with force_untracked_write_mode("error"):
            yield


# ---------------------------------------------------------------------------
# Delegation context
# ---------------------------------------------------------------------------
#
# ``stapel_core.django.jwt.delegation.current_delegation()`` reads a context
# variable that only ``admit()`` sets inside a real request. A unit test of
# code that narrows for delegated requests (a lookup, a library helper) runs
# the block under ``delegated_context()`` instead of faking the variable.
#
# Narrowing is sticky within a scope. A scope pinned by an admission the test
# client did not build (the authenticator called directly, a view dispatched
# on a request object of its own) and a test-client answer that was never
# closed last until the next server-handler start. A suite imports
# the autouse ``delegation_context_clean`` fixture into conftest.py so that
# no test starts inside the previous test's delegation; the import is the
# installation.


def delegated_context(delegation=None, **fields):
    """Run a block as a scope admitted under a delegated token.

    ``with delegated_context(user_id="42"):`` makes ``current_delegation()``
    return a :class:`~stapel_core.django.jwt.delegation.Delegation` built from
    *fields* (defaults fill the rest), or *delegation* itself when given.
    Test-client requests made inside it are nested and inherit it. The
    previous context is restored on exit, whatever the block did.
    """
    from contextlib import contextmanager

    from stapel_core.django.jwt import delegation as _delegation

    if delegation is None:
        values = {
            "user_id": "1",
            "scopes": ("test.read",),
            "actor": "test-client",
            "session_id": "test-session",
            "jti": "test-jti",
            "expires_at": 2**31 - 1,
        }
        values.update(fields)
        delegation = _delegation.Delegation(**values)
    elif fields:
        raise TypeError("pass a Delegation or its fields, not both")

    @contextmanager
    def _scope():
        token = _delegation._CURRENT.set(
            _delegation._Scope(delegation=delegation, pinned=True)
        )
        try:
            yield delegation
        finally:
            _delegation._CURRENT.reset(token)

    return _scope()


def reset_delegation_context() -> None:
    """Drop the delegation scope of the current context (thread or task).

    For use inside one test, after a step that leaves the scope narrowed on
    purpose (a pinned scope, an unconsumed streaming answer) and before a
    step that must run first-party. The autouse fixture does the same
    between tests.
    """
    from stapel_core.django.jwt import delegation as _delegation

    _delegation._CURRENT.set(None)


if _pytest is not None:

    @_pytest.fixture(autouse=True)
    def delegation_context_clean() -> Iterator[None]:
        """Start and end each test with no delegation scope in this thread."""
        reset_delegation_context()
        try:
            yield
        finally:
            reset_delegation_context()
