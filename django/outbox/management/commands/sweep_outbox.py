"""Apply outbox retention (run via cron / celery beat).

    python manage.py sweep_outbox            # count only, deletes nothing
    python manage.py sweep_outbox --apply

Deletes DISPATCHED rows older than ``STAPEL_COMM["OUTBOX_RETENTION_DAYS"]``
(per stream: ``OUTBOX_RETENTION_STREAMS``). Rows that were not delivered, and
parked ones, are never deleted here; the report counts them, because they
still hold their payload.

Exit code: 0 when no row is past its retention, 3 when counting found some,
1 when ``--apply`` left some or a setting cannot be read.
"""
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError

from stapel_core.django.outbox.retention import DEFAULT_BATCH, sweep


#: Exit code of a count that found rows to delete.
EXIT_ROWS_DUE = 3


def _days(keep) -> str:
    return "for ever" if keep is None else f"{keep.total_seconds() / 86400:g}d"


class Command(BaseCommand):
    help = "Count (default) or delete (--apply) delivered outbox rows past their retention."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true", help="Delete the rows (default: only count them)"
        )
        parser.add_argument(
            "--batch", type=int, default=DEFAULT_BATCH, help="Rows per transaction"
        )

    def handle(self, *args, **options):
        if options["batch"] < 1:
            raise CommandError("--batch must be at least 1")
        try:
            report = sweep(apply=options["apply"], batch=options["batch"])
        except ImproperlyConfigured as exc:
            raise CommandError(f"nothing was deleted: {exc}") from exc

        for title, streams in (("expired", report.expired), ("kept", report.kept)):
            for stream in streams:
                self.stdout.write(
                    f"sweep_outbox: {title} {stream.topic!r} rows={stream.rows} "
                    f"oldest={stream.oldest:%Y-%m-%dT%H:%M:%S%z} keep={_days(stream.keep)}"
                )
        for prefix, keep in report.unmatched:
            self.stdout.write(
                f"sweep_outbox: NO TOPIC starts with {prefix!r} "
                f"(OUTBOX_RETENTION_STREAMS, keep={_days(keep)}): a typo, or a "
                "stream without rows"
            )
        self.stdout.write(
            f"sweep_outbox: not covered by retention: undelivered={report.undelivered} "
            f"parked={report.parked}"
        )
        if not report.applied:
            self.stdout.write(
                f"sweep_outbox: DRY RUN, nothing deleted; --apply would delete "
                f"{report.remaining} row(s)"
            )
            if report.remaining:
                raise CommandError(
                    f"sweep_outbox: {report.remaining} row(s) past their retention",
                    returncode=EXIT_ROWS_DUE,
                )
            return
        summary = f"deleted={report.deleted} remaining={report.remaining}"
        if report.remaining:
            raise CommandError(
                f"sweep_outbox: NOT finished, {summary}: rows past their "
                "retention are still there"
            )
        self.stdout.write(f"sweep_outbox: done ({summary})")
