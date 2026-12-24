"""Transactional outbox for Action events (docs: module-communication.md).

A row is inserted in the same transaction as the business mutation; the
event therefore exists iff the transaction committed. Delivery marks
dispatched_at; failures accumulate attempts with exponential backoff and
are retried by the relay until they succeed or the row is parked
(OUTBOX_PARK_AFTER_DAYS). Dispatched rows are deleted by ``sweep_outbox``.
"""
from django.db import models

# The light declaration module, not the package root: models load during app
# population, before the auth machinery the package __init__ pulls in is safe.
from stapel_core.access.declaration import access


@access.ops  # delivery journal: hidden below HIGH, read-only in admin (AS-3)
class OutboxEvent(models.Model):
    # A queued event carries the refs of the entity it describes; the entity
    # holds the claim.
    CDN_EXEMPT_FIELDS = {"event_json": "serialized event in transit; the source entity holds the claim"}

    topic = models.CharField(max_length=255, db_index=True)
    event_json = models.TextField(help_text="Serialized stapel_core.bus.Event")
    created_at = models.DateTimeField(auto_now_add=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    # NULL on a parked row: "due before now" is then never true for it.
    next_attempt_at = models.DateTimeField(auto_now_add=True, db_index=True, null=True)
    first_failed_at = models.DateTimeField(null=True, blank=True)
    parked_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(
                fields=["dispatched_at", "next_attempt_at"],
                name="outbox_pending_idx",
            ),
        ]

    def __str__(self):
        if self.dispatched_at:
            state = "dispatched"
        elif self.parked_at:
            state = f"parked({self.attempts})"
        else:
            state = f"pending({self.attempts})"
        return f"{self.topic} [{state}]"
