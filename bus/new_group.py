"""Where a consumer group that does not exist yet starts reading.

``STAPEL_BUS_NEW_GROUP_START`` (env, then Django setting):

* ``earliest`` (default) — from the oldest entry the broker still holds. What a
  service that must catch up needs, and also what a RENAMED group gets: it runs
  every retained event through the handlers again;
* ``latest`` — only what is published after the group appears.

It is read when a group is created and never moves an existing one. What
"new" means differs per transport: NATS decides per durable; Redis Streams per
topic (a topic added to a running service is a new group on that stream);
Kafka per partition without a committed offset, which also covers a partition
or topic added later and an offset that expired.
"""
from __future__ import annotations

import logging

from ._config import _get

logger = logging.getLogger(__name__)

SETTING = "STAPEL_BUS_NEW_GROUP_START"
EARLIEST = "earliest"
LATEST = "latest"


def new_group_start() -> str:
    """The configured start. Raises ``ValueError`` on an unknown value: the
    position of a new group cannot be corrected by restarting."""
    raw = _get(SETTING, "") or EARLIEST
    value = str(raw).strip().lower()
    if value not in (EARLIEST, LATEST):
        raise ValueError(f"{SETTING} must be {EARLIEST!r} or {LATEST!r}, got {raw!r}")
    return value


def announce_new_group(
    backend: str, group: str, topics, start: str, retained: int | None
) -> None:
    """Say that *group* is new: the one visible sign of a renamed group.

    *retained* is how many entries it starts behind (``earliest``) or leaves
    unread (``latest``); ``None`` when the broker could not be asked cheaply.
    """
    count = "an unknown number of" if retained is None else retained
    effect = (
        f"{count} retained entries will be handled"
        if start == EARLIEST else f"{count} retained entries are skipped"
    )
    logger.warning(
        "%s: NEW consumer group %r on %s, start=%s: %s. If this service "
        "consumed before under another name, stop it and pin the old group "
        '(STAPEL_COMM["SERVICE"], or consume_actions --group).',
        backend, group, list(topics), start, effect,
    )


__all__ = ["EARLIEST", "LATEST", "SETTING", "announce_new_group", "new_group_start"]
