"""Writes the answers that test_expected_account_chains.py compares with.

Not part of the suite. In a checkout of v0.109.5, with this file and
test_expected_account_chains.py copied into its ``tests``::

    pytest tests/pin_expected_account_chains.py

and copy the ``.txt`` back. That release has no call for a class of the host's
own, so ``Host`` is a class that does not make it."""
import textwrap
from unittest.mock import patch

import pytest

from stapel_core.django.jwt import expected_account as rule
from tests import test_expected_account_chains as chains
from tests.test_expected_account_chains import service  # noqa: F401  (a fixture)

pytestmark = pytest.mark.django_db

HEADER = """\
# The answers of stapel-core 0.109.5, written by pin_expected_account_chains.py.
# A line with = has the answers, and the lines below it the chains that give them.
# Chain: J JWTCookieAuthentication, C Core, H Host, S Silent, N Nobody, R Raises,
#   D SessionAuthentication.
# Answer: A or B, the account it runs as; - nobody; 1, 3, 9 for 401, 403, 409.
# One answer for a request of CARRIED, first without the middleware, then with it
#   (. where the middleware itself answers). Chains of four: LONG, without it.
"""


def test_write():
    assert not hasattr(rule, "enforce_expected_account"), "not the code of 0.109.5"
    short = [chains.request_with(carried, middleware)
             for middleware in (False, True) for carried in chains.CARRIED]
    long = [chains.request_with(carried, False) for carried in chains.LONG]
    groups = {}
    with patch.object(rule, "enforce_expected_account", lambda *a: None, create=True):
        for requests, those in ((short, chains.up_to_three()), (long, chains.of_four())):
            for chain in those:
                answers = "".join(
                    "." if answer is not None else chains.ANSWERS[chains.outcome(http, chain)]
                    for http, answer in requests)
                groups.setdefault(answers, []).append(chains.name(chain))
    chains.PINNED.write_text(HEADER + "".join(
        f"= {answers}\n{textwrap.fill(' '.join(names), 99)}\n"
        for answers, names in groups.items()))
