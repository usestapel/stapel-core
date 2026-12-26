"""The functions that turn a token or a session into a user name one guard.

An AST walk over the package's own sources, in the manner of
``test_delegation_sweep``: the places that resolve a user are found, not
listed, and each must be classified below. A new one fails here until someone
puts it behind ``stapel_core.django.jwt.guard`` (or states why it names nobody).

A function is found when it calls a token reader, a resolver or the guard by
name, or is a backend's ``get_user``. What this cannot see:

* a guard call whose result is ignored: a call is counted, not its effect;
* a user id read from the session (``request.session[SESSION_KEY]``);
* a row looked up directly from claims somebody else passed in
  (``User.objects.get(pk=claims["user_id"])``);
* ``core/``, resolvers outside this package, and a call made through
  ``getattr`` with a computed name.

What a refused account meets is tested in ``test_inactive_identity``.
"""
import ast
from pathlib import Path

from stapel_core.testing import iter_own_sources

REPO = Path(__file__).resolve().parent.parent

#: Reading a token, or exchanging one.
TOKEN_READERS = {
    "validate_token", "validate_delegated_token", "refresh_access_token",
    "decode_token",
}
#: The functions that turn token claims into a user row.
RESOLVERS = {
    "get_or_create_user_from_jwt", "resolve_jwt_user", "_resolve_jwt_user",
    "_get_or_create_user_from_jwt", "load_user_by_uid", "_stored_user",
}
#: The guard. ``session_backend_user`` and ``guard_session_user`` call it.
GUARDS = {"account_refusal", "session_backend_user", "guard_session_user"}
#: Loading a user row.
ROW_READS = {"get", "filter", "_get_or_create_user_from_jwt"}

GUARD = "asks the guard itself"
VIA_RESOLVER = "hands the claims to a resolver that asks the guard"
INNER = "called by _resolve_jwt_user alone, after the guard"
NO_USER = "names no user"

#: (path, function) -> how the account is judged
ENTRY_POINTS = {
    ("django/jwt/utils.py", "_resolve_jwt_user"): GUARD,
    ("django/jwt/utils.py", "load_user_by_uid"): GUARD,
    ("django/jwt/delegation.py", "_stored_user"): GUARD,
    ("django/jwt/provider.py", "JWTProvider.refresh_access_token"): GUARD,
    ("django/jwt/session.py", "EmailAuthBackend.get_user"): GUARD,
    ("django/jwt/backends.py", "JWTAuthBackend.get_user"): GUARD,
    ("django/jwt/middleware.py", "JWTAuthMiddleware.process_request"): GUARD,
    ("django/jwt/expected_account.py", "_token_is_current"): GUARD,
    ("django/jwt/utils.py", "get_or_create_user_from_jwt"): VIA_RESOLVER,
    ("django/jwt/utils.py", "resolve_jwt_user"): VIA_RESOLVER,
    ("django/jwt/middleware.py", "JWTAuthMiddleware._authenticate"): VIA_RESOLVER,
    ("django/jwt/middleware.py", "JWTAuthMiddleware._do_refresh"): VIA_RESOLVER,
    ("django/jwt/middleware.py", "JWTAuthMiddleware._login_user"): VIA_RESOLVER,
    ("django/jwt/authentication.py", "JWTCookieAuthentication._authenticate"): VIA_RESOLVER,
    ("django/jwt/backends.py", "JWTAuthBackend.authenticate"): VIA_RESOLVER,
    ("django/jwt/channels.py", "_authenticate_token"): VIA_RESOLVER,
    ("django/jwt/channels.py", "_authenticate_cookie"): VIA_RESOLVER,
    ("django/jwt/views.py", "JWTRefreshView.post"): VIA_RESOLVER,
    ("django/jwt/delegation.py", "admit"): VIA_RESOLVER,
    ("django/jwt/utils.py", "_get_or_create_user_from_jwt"): INNER,
    # Verifies a delegated token; admit() goes on to _stored_user.
    ("django/jwt/provider.py", "JWTProvider.validate_delegated_token"): NO_USER,
    # Reads the token type to route the request; the claims go no further.
    ("django/jwt/delegation.py", "is_delegated_token"): NO_USER,
    # Compares the account a token claims with the one the request names; the
    # answer can only refuse the request.
    ("django/jwt/expected_account.py", "tokens_claim"): NO_USER,
    # Says that a request that resolved nobody is that account's own.
    ("django/jwt/expected_account.py", "tokens_were_issued_to"): NO_USER,
    # Whether a refused handshake is told why; nobody is admitted by it.
    ("django/jwt/channels.py", "_signed_by_the_issuer"): NO_USER,
    # Revokes the presented token by its jti, whoever holds it.
    ("django/jwt/provider.py", "JWTProvider.blacklist_token"): NO_USER,
    # Whether jwt/status calls a presented token valid. The user and profile it
    # reports are request.user, which the middleware resolved.
    ("django/jwt/views.py", "_usable"): GUARD,
    # Compares the users two presented tokens name; the views resolve nobody by
    # it, and a token is issued through JWTRefreshView.post's loader.
    ("django/jwt/views.py", "_bearer_of_the_same_user"): NO_USER,
    # Reads the claims of the user the request already has.
    ("django/jwt/claims.py", "_verified_claims"): NO_USER,
}

#: Who may establish a Django session.
LOGIN_CALLERS = {
    ("django/jwt/middleware.py", "JWTAuthMiddleware._login_user"),
    # A password checked by the form, through ModelBackend.
    ("django/jwt/login_views.py", "JWTCookieLoginView.form_valid"),
}


def _functions():
    """``(path, qualified name, node)`` of every function outside the tests."""
    for source in iter_own_sources(REPO):
        rel = source.relative_to(REPO).as_posix()
        if rel.startswith("tests/"):
            continue
        stack = [((), ast.parse(source.read_text(encoding="utf-8"), filename=rel))]
        while stack:
            names, node = stack.pop()
            for child in ast.iter_child_nodes(node):
                here = names
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    here = (*names, child.name)
                    if not isinstance(child, ast.ClassDef):
                        yield rel, ".".join(here), child
                stack.append((here, child))


def _calls(function, names) -> list[int]:
    """Lines on which *function* calls or passes one of *names*."""
    lines = []
    for node in ast.walk(function):
        if isinstance(node, ast.Call):
            for used in (node.func, *node.args):
                if getattr(used, "attr", getattr(used, "id", None)) in names:
                    lines.append(node.lineno)
    return sorted(lines)


def _is_auth_backend_get_user(name, function) -> bool:
    return name.endswith(".get_user") and len(function.args.args) == 2


def _entry_points():
    found = {}
    for rel, name, function in _functions():
        # core/ is framework-free: its token manager knows no user rows.
        if rel.startswith("core/"):
            continue
        if (
            _calls(function, TOKEN_READERS | RESOLVERS | GUARDS)
            or _is_auth_backend_get_user(name, function)
            or name in RESOLVERS
        ) and rel != "django/jwt/guard.py":
            found[(rel, name)] = function
    return found


def test_every_entry_point_is_classified():
    found = set(_entry_points())
    assert found == set(ENTRY_POINTS), (
        "A path that resolves a user from a token or a session appeared or went. "
        "Put it behind stapel_core.django.jwt.guard and classify it.\n"
        f"  not classified: {sorted(found - set(ENTRY_POINTS))}\n"
        f"  classified, not found: {sorted(set(ENTRY_POINTS) - found)}"
    )


def test_each_one_reaches_the_guard():
    found = _entry_points()
    for key, how in ENTRY_POINTS.items():
        names = {GUARD: GUARDS, VIA_RESOLVER: RESOLVERS}.get(how)
        assert names is None or _calls(found[key], names), f"{key} does not: {how}"


def test_the_row_writer_has_one_caller():
    callers = {
        (rel, name) for rel, name, function in _functions()
        if _calls(function, {"_get_or_create_user_from_jwt"})
    }
    assert callers == {("django/jwt/utils.py", "_resolve_jwt_user")}


def test_the_resolvers_ask_before_they_read_a_row():
    found = _entry_points()
    for name in ("_resolve_jwt_user", "load_user_by_uid", "_stored_user"):
        (function,) = [f for (_, n), f in found.items() if n == name]
        rows = _calls(function, ROW_READS)
        assert rows, f"{name}: the walk no longer sees the row being read"
        assert _calls(function, {"account_refusal"})[0] < rows[0], name


def test_the_sync_looks_at_the_row_before_it_writes():
    (sync,) = [f for _, n, f in _functions() if n == "_sync_user_from_jwt"]
    writes = [
        node.lineno for node in ast.walk(sync)
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Attribute)
    ]
    assert writes and _calls(sync, {"row_refusal"})[0] < min(writes)


def test_only_known_functions_establish_a_session():
    callers = {
        (rel, name) for rel, name, function in _functions()
        if any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "login"
            for node in ast.walk(function)
        )
    }
    assert callers == LOGIN_CALLERS


def test_the_facts_are_read_by_the_guard_alone():
    """Whoever asks one of them directly has its own order of decisions."""
    facts = {"is_user_tombstoned", "is_user_deactivated", "_tombstoned", "_deactivated"}
    readers = {(rel, name) for rel, name, f in _functions() if _calls(f, facts)}
    assert readers == {
        ("django/jwt/guard.py", "account_refusal"),
        ("django/jwt/utils.py", "_tombstoned"),
        ("django/jwt/utils.py", "_deactivated"),
        # An operator's report before a repair; a row written from an event.
        # No token and no session in either.
        ("django/management/commands/rekey_shadow_user.py", "_lifecycle_problems"),
        ("django/users/shadow.py", "ensure_shadow_user"),
        ("django/management/commands/lift_tombstones.py", "Command.handle"),
    }
