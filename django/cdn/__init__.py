"""CDN refs in Django models: the claiming field types and their registry.

    from stapel_core.django.cdn import CdnClaim, CdnRefField, CdnRefListField

See ``claims.py`` for the mechanism and ``fields.py`` for the types.
"""
from .claims import CdnClaim, UntrackedCdnRefWrite
from .fields import CdnImageField, CdnImageListField, CdnRefField, CdnRefListField

__all__ = [
    "CdnClaim",
    "CdnImageField",
    "CdnImageListField",
    "CdnRefField",
    "CdnRefListField",
    "UntrackedCdnRefWrite",
]
