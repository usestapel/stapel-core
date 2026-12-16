"""Find CDN refs stored outside a claiming field — in the data.

    manage.py cdn_claims_audit [--sample 500] [--json]

The boot check E003 and the lint read declarations; neither can see a ref
inside a field with a neutral name (a ``body`` with embedded refs, a JSON
``blocks`` column). This walks real rows: for every installed model, the most
recent ``--sample`` rows (by ``auto_now``/``auto_now_add``, else pk) of each text and JSON column that is not a
``CdnRef*`` field, not exempt (``CDN_EXEMPT_FIELDS`` /
``STAPEL_CDN_CLAIMS["EXEMPT_FIELDS"]``) and not a source of a claim's
``extra_refs`` (named in its ``watch``) are searched for the hash-ref shape.
That shape is distinctive, so a hit is a fact: ``model.field: N of M sampled
rows hold CDN refs outside a claiming field``, exit 1.

Cannot see: an empty table, rows older than the sample, a ref stored outside
Django. Every cap is printed (``truncated at N``).
"""
from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def holds_ref(value) -> bool:
    from stapel_core.django.cdn.claims import CDN_HASH_REF_SEARCH_RE

    return any(CDN_HASH_REF_SEARCH_RE.search(s) for s in _strings(value))


def audited_fields(model) -> list:
    """The columns of *model* the audit reads."""
    from stapel_core.django.cdn.checks import _is_text_column
    from stapel_core.django.cdn.claims import claim_for, is_exempt

    covered: set = set()
    claim = claim_for(model)
    if claim is not None and claim.declared.extra_refs is not None:
        covered = set(claim.declared.watch)
    out = []
    for f in model._meta.local_concrete_fields:
        if getattr(f, "_cdn_holds_refs", False) or not _is_text_column(f):
            continue
        if f.name in covered or is_exempt(model, f.name):
            continue
        out.append(f)
    return out


def audit_model(model, sample: int) -> dict:
    fields = audited_fields(model)
    report = {"model": model._meta.label, "sampled": 0, "truncated": False,
              "fields": {}, "skipped": None}
    if not fields:
        return report
    from django.db import router, transaction

    from stapel_core.django.cdn.claims import timestamp_field

    try:
        # A savepoint, so a missing table cannot poison a caller's transaction.
        ts = timestamp_field(model)
        order = (f"-{ts.name}", "-pk") if ts is not None else ("-pk",)
        with transaction.atomic(using=router.db_for_read(model)):
            rows = list(
                model._base_manager.order_by(*order)
                .values_list(*[f.attname for f in fields])[: sample + 1]
            )
    except Exception as exc:  # a table that does not exist here, a dead DB alias
        report["skipped"] = f"{type(exc).__name__}: {exc}"
        return report
    if len(rows) > sample:
        report["truncated"] = True
        rows = rows[:sample]
    report["sampled"] = len(rows)
    for index, f in enumerate(fields):
        hits = sum(1 for row in rows if holds_ref(row[index]))
        if hits:
            report["fields"][f.name] = hits
    return report


class Command(BaseCommand):
    help = "Report CDN refs held in columns that are not CdnRef* fields (exit 1 on a hit)."

    def add_arguments(self, parser):
        parser.add_argument("--sample", type=int, default=500,
                            help="Most recent rows per model to read (default 500).")
        parser.add_argument("--json", action="store_true", dest="as_json")

    def handle(self, *args, **options):
        from django.apps import apps

        sample = max(1, int(options["sample"]))
        reports = []
        for model in apps.get_models():
            meta = model._meta
            if meta.proxy or meta.swapped or meta.abstract:
                continue
            reports.append(audit_model(model, sample))

        hits = [(r, name, n) for r in reports for name, n in sorted(r["fields"].items())]
        truncated = [r["model"] for r in reports if r["truncated"]]
        skipped = [r for r in reports if r["skipped"]]

        if options.get("as_json"):
            self.stdout.write(json.dumps({
                "sample": sample,
                "models": len(reports),
                "truncated_at": sample,
                "truncated_models": truncated,
                "skipped": [{"model": r["model"], "reason": r["skipped"]} for r in skipped],
                "hits": [{"model": r["model"], "field": name, "rows": n, "sampled": r["sampled"]}
                         for r, name, n in hits],
            }, sort_keys=True))
        else:
            for r, name, n in hits:
                self.stdout.write(
                    f"{r['model']}.{name}: {n} of {r['sampled']} sampled rows hold "
                    "CDN refs outside a claiming field"
                )
            for r in skipped:
                self.stdout.write(f"{r['model']}: skipped ({r['skipped']})")
            self.stdout.write(
                f"audited {len(reports)} models, {sum(r['sampled'] for r in reports)} rows; "
                f"{len(hits)} field(s) with refs outside a claim"
                + (f"; truncated at {sample} rows for {len(truncated)} model(s)" if truncated else "")
            )
        if hits:
            raise CommandError(
                f"{len(hits)} field(s) hold CDN refs outside a claiming field", returncode=1
            )
