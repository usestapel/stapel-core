"""Core's user model app, the one seam that materialises a shadow row, and the
one answer to "is this account a guest"."""

from .guest import guest_status
from .shadow import ensure_shadow_user

__all__ = ["ensure_shadow_user", "guest_status"]
