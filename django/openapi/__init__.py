"""Backward-compatibility re-exports for openapi module.

Exported lazily (PEP 562): a settings module imports ``.swagger`` from this
package, and that must not import Django REST Framework.
"""

from importlib import import_module

# Exported name -> the module that defines it.
_LAZY_EXPORTS = {
    "StapelErrorSerializer": "stapel_core.django.api.errors",
    "extend_schema": "stapel_core.django.openapi.schemas",
    "get_error_responses": "stapel_core.django.openapi.schemas",
}

__all__ = list(_LAZY_EXPORTS)


def __getattr__(name):
    try:
        module_path = _LAZY_EXPORTS[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    value = getattr(import_module(module_path), name)
    globals()[name] = value  # cache so __getattr__ runs once per name
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
