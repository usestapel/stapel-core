"""List, retry or discard parked outbox rows.

    python manage.py redrive_outbox                  # list
    python manage.py redrive_outbox 17 42            # send these again
    python manage.py redrive_outbox --topic user.deleted
    python manage.py redrive_outbox --all
    python manage.py redrive_outbox 17 --discard     # delete, never delivered

A retried row starts a new retry ladder; the relay picks it up on its next
pass. Only parked rows are touched, so repeating a command is harmless.
"""
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from stapel_core.django.outbox.retention import delete_rows
from stapel_core.django.outbox.status import parked_rows


class Command(BaseCommand):
    help = "List parked outbox rows, or send them again by id, stream or all."

    def add_arguments(self, parser):
        parser.add_argument("ids", nargs="*", type=int, help="Row ids")
        parser.add_argument("--topic", help="Every parked row of this event name")
        parser.add_argument("--all", action="store_true", help="Every parked row")
        parser.add_argument(
            "--discard", action="store_true",
            help="Delete the rows named by id: the events are never delivered",
        )
        parser.add_argument("--limit", type=int, default=50, help="Rows listed")

    def handle(self, *args, **options):
        ids, topic = options["ids"], options["topic"]
        chosen = sum(map(bool, (ids, topic, options["all"])))
        if chosen > 1:
            raise CommandError("give ids, --topic or --all, not several")
        if options["discard"] and not ids:
            raise CommandError("--discard needs row ids")
        if not chosen:
            return self._list(options["limit"])

        rows = parked_rows()
        if ids:
            rows = rows.filter(pk__in=ids)
            missing = sorted(set(ids) - set(rows.values_list("pk", flat=True)))
            if missing:
                self.stderr.write(
                    "redrive_outbox: not parked, left alone: "
                    + ", ".join(map(str, missing))
                )
        elif topic:
            rows = rows.filter(topic=topic)

        if options["discard"]:
            deleted = delete_rows(rows)
            self.stdout.write(f"redrive_outbox: discarded={deleted}")
            return
        count = rows.update(
            parked_at=None, first_failed_at=None, attempts=0,
            next_attempt_at=timezone.now(),
        )
        self.stdout.write(f"redrive_outbox: requeued={count}")

    def _list(self, limit: int) -> None:
        rows = parked_rows()
        for row in rows.order_by("created_at")[:max(0, limit)]:
            self.stdout.write(
                f"{row.pk} {row.topic} created={row.created_at:%Y-%m-%dT%H:%M:%S%z} "
                f"parked={row.parked_at:%Y-%m-%dT%H:%M:%S%z} attempts={row.attempts} "
                f"error={row.last_error}"
            )
        self.stdout.write(f"redrive_outbox: parked={rows.count()}")
