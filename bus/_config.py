"""
Connection settings for bus backends.

Resolution order for every value: environment variable first, then the
Django setting of the same name, then the default — a deployment switches
transports and endpoints purely through the environment (12-factor), while
tests keep configuring Django settings.
"""
from __future__ import annotations

import logging
import math
import os

logger = logging.getLogger(__name__)


def _get(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value:
        return value
    try:
        from django.conf import settings

        return getattr(settings, name, default) or default
    except Exception:  # settings not configured (plain scripts)
        return default


#: Settings in seconds: name -> (default, is 0 a value). See ``seconds()``.
SECONDS_SETTINGS = {
    "STAPEL_BUS_CONNECT_TIMEOUT": (3.0, False),
    "STAPEL_BUS_PUBLISH_TIMEOUT": (3.0, False),
    "STAPEL_BUS_CONNECT_RETRY_SECONDS": (5.0, True),
}
#: Longest value accepted; a longer one is a typo (milliseconds).
MAX_SECONDS = 86_400.0

_reported: set[tuple[str, str]] = set()


def _raw(name: str):
    """Like ``_get``, but a Django setting of ``0`` is a value, not "unset"."""
    value = os.environ.get(name)
    if value:
        return value
    try:
        from django.conf import settings

        value = getattr(settings, name, None)
    except Exception:  # settings not configured (plain scripts)
        return None
    return None if value == "" else value


def _parse_seconds(name: str) -> tuple[float, object]:
    """``(value, rejected)``; *rejected* is the raw value the default replaces."""
    default, zero_allowed = SECONDS_SETTINGS[name]
    raw = _raw(name)
    if raw is None:
        return default, None
    try:
        value = math.nan if isinstance(raw, bool) else float(raw)
    except (TypeError, ValueError):
        value = math.nan
    if 0 < value <= MAX_SECONDS or (value == 0 and zero_allowed):
        return value, None
    return default, raw


def seconds(name: str) -> float:
    """The value of a ``SECONDS_SETTINGS`` entry. An unusable one is replaced
    by the default and reported once (``stapel_core.bus.W003`` at start)."""
    value, rejected = _parse_seconds(name)
    if rejected is not None and (name, repr(rejected)) not in _reported:
        _reported.add((name, repr(rejected)))
        logger.warning("%s=%r is not usable, using %gs", name, rejected, value)
    return value


def rejected_seconds() -> list[tuple[str, object, float]]:
    """``(name, raw value, default in use)`` of every unusable setting."""
    found = []
    for name in SECONDS_SETTINGS:
        value, rejected = _parse_seconds(name)
        if rejected is not None:
            found.append((name, rejected, value))
    return found


class KafkaBusConfig:
    @staticmethod
    def _base() -> dict:
        cfg: dict = {
            "bootstrap.servers": _get("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092"),
        }
        protocol = _get("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
        if protocol != "PLAINTEXT":
            cfg["security.protocol"] = protocol
        mechanism = _get("KAFKA_SASL_MECHANISM", "")
        if mechanism:
            cfg["sasl.mechanism"] = mechanism
            cfg["sasl.username"] = _get("KAFKA_SASL_USERNAME", "")
            cfg["sasl.password"] = _get("KAFKA_SASL_PASSWORD", "")
        return cfg

    @classmethod
    def producer_config(cls) -> dict:
        return {**cls._base(), "acks": "all"}

    @classmethod
    def consumer_config(cls, group: str) -> dict:
        from .new_group import new_group_start

        return {
            **cls._base(),
            "group.id": group,
            # Applies to a partition without a committed offset.
            "auto.offset.reset": new_group_start(),
            "enable.auto.commit": False,
        }

    @classmethod
    def admin_config(cls) -> dict:
        return dict(cls._base())

    @staticmethod
    def provision_topics() -> bool:
        """Whether a consumer creates the topics it subscribes to.

        On by default (see `KafkaBus._provision_topics`). A deployment where
        topics are owned by an infra team / terraform and applications hold no
        create ACL sets ``KAFKA_PROVISION_TOPICS=false``.
        """
        return _get("KAFKA_PROVISION_TOPICS", "true").strip().lower() not in (
            "0", "false", "no", "off",
        )

    @staticmethod
    def topic_partitions() -> int:
        return int(_get("KAFKA_TOPIC_PARTITIONS", "1"))

    @staticmethod
    def topic_replication() -> int:
        return int(_get("KAFKA_TOPIC_REPLICATION_FACTOR", "1"))


class NatsBusConfig:
    """JetStream backend configuration.

    NATS_URL                 broker address        (nats://nats:4222)
    STAPEL_NATS_STREAM       JetStream stream name (stapel-events)
    STAPEL_NATS_EVENT_PREFIX subject prefix        (stapel.evt)

    STAPEL_BUS_CONNECT_TIMEOUT        seconds a publisher waits for its first
                                      connection (3)
    STAPEL_BUS_PUBLISH_TIMEOUT        seconds a publish waits for the ack (3)
    STAPEL_BUS_CONNECT_RETRY_SECONDS  after a failed connect, publishes fail
                                      at once for this long (5; 0: never)

    Every bus topic maps to the subject ``<prefix>.<topic>``; the stream
    captures ``<prefix>.>`` so new topics need no broker-side changes.
    """

    @staticmethod
    def url() -> str:
        return _get("NATS_URL", "nats://nats:4222")

    @staticmethod
    def stream() -> str:
        return _get("STAPEL_NATS_STREAM", "stapel-events")

    @staticmethod
    def subject_prefix() -> str:
        return _get("STAPEL_NATS_EVENT_PREFIX", "stapel.evt")

    @classmethod
    def subject_for(cls, topic: str) -> str:
        return f"{cls.subject_prefix()}.{topic}"

    @staticmethod
    def connect_timeout() -> float:
        return seconds("STAPEL_BUS_CONNECT_TIMEOUT")

    @staticmethod
    def publish_timeout() -> float:
        return seconds("STAPEL_BUS_PUBLISH_TIMEOUT")

    @staticmethod
    def connect_retry_seconds() -> float:
        return seconds("STAPEL_BUS_CONNECT_RETRY_SECONDS")


class RedisStreamsBusConfig:
    """Redis Streams backend configuration.

    STAPEL_REDIS_BUS_URL          dedicated bus connection (falls back to
                                   REDIS_URL, the same instance django-redis
                                   already uses for cache/sessions — fine for
                                   a dev box; production should point this at
                                   its own Redis so a cache flush cannot also
                                   wipe consumer groups/pending entries)
    STAPEL_REDIS_BUS_CLAIM_IDLE_MS minimum idle time (ms) before a pending
                                   entry is considered abandoned and eligible
                                   for XAUTOCLAIM by another consumer
    STAPEL_REDIS_BUS_STREAM_MAXLEN approximate cap on stream length (XADD
                                   MAXLEN ~); 0 disables trimming

    A bus topic maps 1:1 to a stream key of the same name (no prefixing —
    mirrors the Kafka backend, where topic == Kafka topic verbatim).
    """

    @staticmethod
    def url() -> str:
        return _get("STAPEL_REDIS_BUS_URL", "") or _get("REDIS_URL", "redis://redis:6379/0")

    @staticmethod
    def claim_idle_ms() -> int:
        return int(_get("STAPEL_REDIS_BUS_CLAIM_IDLE_MS", "60000"))

    @staticmethod
    def maxlen() -> int:
        return int(_get("STAPEL_REDIS_BUS_STREAM_MAXLEN", "100000"))
