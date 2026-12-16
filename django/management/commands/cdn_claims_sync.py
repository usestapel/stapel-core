"""Re-assert every CDN claim additively: the reconcile and the backfill.

    manage.py cdn_claims_sync [--app LABEL] [--model app.Model] [--since 72h]
                              [--limit N] [--dry-run] [--json]
                              [--fail-on-unresolved]

For each registered claim model (``stapel_core.django.cdn.claims``) the rows
are read (only the ref and ``watch`` fields) and each live row's claim is
asserted with ``old=[]`` — so a run can only ADD claims, never release, and
may run before, during and after traffic, any number of times.

With the ``cdn.refs_sync`` comm Function reachable the run is measured:
``added`` is the number of claims that were missing (drift repaired) and
``unresolved`` the refs whose media no longer exists (already lost). Without
it the claims go out on the bus and the run prints ``unmeasured``.

Exit status: non-zero when a publish failed, or — with
``--fail-on-unresolved`` — when a ref is unresolved. The dry run counts with
the same planner as the apply.
"""
from __future__ import annotations

import json
import re
from contextlib import nullcontext
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.utils import timezone

_SINCE_RE = re.compile(r"^\s*(\d+)\s*([smhdw])\s*$")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def parse_since(value: str) -> timedelta:
    match = _SINCE_RE.match(value or "")
    if not match:
        raise CommandError(f"--since expects a number and a unit (s/m/h/d/w), e.g. 72h; got {value!r}")
    return timedelta(**{_UNITS[match.group(2)]: int(match.group(1))})


def timestamp_field(model):
    from stapel_core.django.cdn.claims import timestamp_field as _timestamp_field

    return _timestamp_field(model)


class Command(BaseCommand):
    help = ("Re-assert CDN claims of every claim model additively (idempotent). "
            "--since filters on auto_now, which QuerySet.update()/F() writes do not "
            "bump: schedule a full scan as well (get_cdn_claims_beat_schedule does).")

    def add_arguments(self, parser):
        parser.add_argument("--app", help="Only claim models of this app label.")
        parser.add_argument("--model", help="Only this model (app_label.ModelName).")
        parser.add_argument("--since", help="Only rows whose auto_now/auto_now_add "
                            "timestamp is inside this window (e.g. 72h); models "
                            "without one are scanned in full.")
        parser.add_argument("--limit", type=int, help="At most N rows per model.")
        parser.add_argument("--dry-run", action="store_true",
                            help="Count what would be asserted; publish nothing.")
        parser.add_argument("--json", action="store_true", dest="as_json",
                            help="Print one JSON document.")
        parser.add_argument("--fail-on-unresolved", action="store_true",
                            help="Exit non-zero when a ref's media no longer exists.")

    def handle(self, *args, **options):
        from stapel_core.django.cdn.claims import ResyncResult, registered_claims, resync

        claims = registered_claims()
        if options.get("app"):
            claims = [c for c in claims if c.model._meta.app_label == options["app"]]
        if options.get("model"):
            wanted = options["model"].lower()
            claims = [c for c in claims if c.model._meta.label_lower == wanted]
            if not claims:
                raise CommandError(f"{options['model']} is not a registered CDN claim model")

        since = parse_since(options["since"]) if options.get("since") else None
        cutoff = timezone.now() - since if since else None
        dry_run = bool(options.get("dry_run"))

        results = []
        for claim in claims:
            qs = claim.model._base_manager.all()
            window = None
            if cutoff is not None:
                ts = timestamp_field(claim.model)
                if ts is not None:
                    qs = qs.filter(**{f"{ts.name}__gte": cutoff})
                    window = ts.name
            try:
                # A savepoint only inside a caller's transaction (where a failed
                # query would poison it); otherwise no long transaction.
                guard = (transaction.atomic(using=qs.db)
                         if transaction.get_connection(qs.db).in_atomic_block else nullcontext())
                with guard:
                    result = resync(qs.order_by("pk"), dry_run=dry_run, limit=options.get("limit"))
                error = None
            except DatabaseError as exc:  # e.g. a table this database does not have
                result = ResyncResult(model=claim.model._meta.label, failed=1)
                error = f"{type(exc).__name__}: {exc}"
            row = result.as_dict()
            row["window_field"] = window
            row["error"] = error
            results.append((result, row))

        failed = sum(r.failed for r, _ in results)
        unresolved = sum(r.unresolved for r, _ in results)
        measured = all(r.measured for r, _ in results) if results else True
        totals = {
            "models": len(results),
            "scanned": sum(r.scanned for r, _ in results),
            "claims": sum(r.claims for r, _ in results),
            "refs": sum(r.refs for r, _ in results),
            "published": sum(r.published for r, _ in results),
            "failed": failed,
            "measured": measured,
            "added": sum(r.added for r, _ in results) if measured else None,
            "unresolved": unresolved if measured else None,
        }

        if options.get("as_json"):
            self.stdout.write(json.dumps({
                "dry_run": dry_run,
                "measured": measured,
                "since": options.get("since"),
                "models": [row for _, row in results],
                "totals": totals,
            }, sort_keys=True))
        else:
            if not results:
                self.stdout.write("checked 0 claim models (none registered in this process)")
            for result, row in results:
                line = (f"{result.model}: scanned {result.scanned}, claims {result.claims}, "
                        f"refs {result.refs}")
                if row["window_field"]:
                    line += f" (since {options['since']} by {row['window_field']})"
                elif cutoff is not None:
                    line += " (no timestamp field: full scan)"
                if dry_run:
                    line += ", dry run"
                elif result.measured:
                    line += (f", added {result.added}, unresolved {result.unresolved}, "
                             f"failed {result.failed}")
                else:
                    line += f", published {result.published}, unmeasured, failed {result.failed}"
                if row["error"]:
                    line += f" ({row['error']})"
                self.stdout.write(line)
                for ref in result.unresolved_refs[:20]:
                    self.stdout.write(f"  unresolved: {ref}")
                if len(result.unresolved_refs) > 20:
                    self.stdout.write(f"  unresolved list truncated at 20 of {len(result.unresolved_refs)}")

        if failed:
            raise CommandError(f"{failed} claim publish(es) failed", returncode=1)
        if options.get("fail_on_unresolved") and unresolved:
            raise CommandError(f"{unresolved} unresolved ref(s)", returncode=1)
