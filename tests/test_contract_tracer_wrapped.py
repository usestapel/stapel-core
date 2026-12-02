"""The error-code tracer follows every wrapped function, not one per decorator.

``functools.wraps`` decorators produce one wrapper function per decorated
function, all sharing the decorator's code object. A tracer that remembers
what it walked by code object walks the first wrapper only, and every other
function behind the same decorator silently contributes no error codes.
"""
import functools

from rest_framework.views import APIView

from stapel_core.django.openapi.contract import _CodeWalker, collect_error_codes

ERR_409_ALPHA = "error.409.tracer_probe_alpha"
ERR_410_BETA = "error.410.tracer_probe_beta"
ERR_422_GAMMA = "error.422.tracer_probe_gamma"
REGISTRY = {ERR_409_ALPHA: 409, ERR_410_BETA: 410, ERR_422_GAMMA: 422}


class ProbeError(Exception):
    pass


def traced(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        return func(*args, **kwargs)

    return wrapper


@traced
def reserve_slot(slot):
    if slot:
        raise ProbeError(ERR_409_ALPHA)


@traced
def load_archive(name):
    if not name:
        raise ProbeError(ERR_410_BETA)


@traced
def check_quota(amount):
    if amount > 3:
        raise ProbeError(ERR_422_GAMMA)


class TwoServicesView(APIView):
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        reserve_slot(1)
        load_archive("")


class ThirdServiceView(APIView):
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        check_quota(5)
        reserve_slot(1)


def test_wrappers_share_one_code_object():
    # The premise: what the tracer used to key on is the same for all three.
    assert reserve_slot.__code__ is load_archive.__code__ is check_quota.__code__


def test_every_service_behind_one_decorator_is_traced():
    by_status, unregistered = collect_error_codes(
        TwoServicesView(), "post", registry=REGISTRY
    )
    assert by_status == {409: [ERR_409_ALPHA], 410: [ERR_410_BETA]}
    assert unregistered == set()


def test_order_does_not_decide_what_is_traced():
    by_status, _ = collect_error_codes(ThirdServiceView(), "post", registry=REGISTRY)
    assert by_status == {409: [ERR_409_ALPHA], 422: [ERR_422_GAMMA]}


def test_one_walker_traces_each_wrapper_once():
    walker = _CodeWalker(REGISTRY, packages=(__name__.split(".", 1)[0],))
    for _ in range(2):
        walker.walk(reserve_slot)
        walker.walk(load_archive)
        walker.walk(check_quota)
    assert walker.codes == {ERR_409_ALPHA, ERR_410_BETA, ERR_422_GAMMA}
