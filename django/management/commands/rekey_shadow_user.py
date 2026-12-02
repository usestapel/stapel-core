"""Move a mirrored user row onto the id the issuer now uses for that person.

The token seam no longer does this on its own: under the default
``STAPEL_JWT_SHADOW_IDENTITY_CONFLICT = "keep_both"`` a username collision
creates a second row and nothing is deleted. A deployment that restored a
service database from before an account's issuer id changed moves the old row
here, explicitly, once it knows the two ids are one person.

The move is a delete and a re-create, exactly like the seam's ``rekey`` mode:
every row that cascades from the old one is deleted with it. The dry run (the
default) lists those rows per model; ``--apply`` performs the move. Column
values, group and permission memberships are carried over. The delete runs
inside ``shadow_rekey`` so no deletion tombstone is published for the old id.

Consumer mode only: at the issuer the user table IS the account store, and
moving a primary key there is not bookkeeping.

Usage::

    python manage.py rekey_shadow_user <old_id> <new_id>          # dry run
    python manage.py rekey_shadow_user <old_id> <new_id> --apply
"""
from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError


def _cascade_counts(user, using):
    """``{model label: rows}`` that deleting *user* removes, itself included."""
    from django.db.models.deletion import Collector

    collector = Collector(using=using)
    collector.collect([user])
    counts: dict[str, int] = {}
    for model, instances in collector.data.items():
        counts[model._meta.label] = counts.get(model._meta.label, 0) + len(instances)
    for qs in collector.fast_deletes:
        label = qs.model._meta.label
        counts[label] = counts.get(label, 0) + qs.count()
    return {label: n for label, n in sorted(counts.items()) if n}


class Command(BaseCommand):
    help = (
        "Move a mirrored (shadow) user row from OLD_ID to NEW_ID. Dry run by "
        "default; --apply to act."
    )

    def add_arguments(self, parser):
        parser.add_argument("old_id")
        parser.add_argument("new_id")
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Perform the move. Without it nothing is written.",
        )

    def handle(self, *args, old_id, new_id, apply=False, **options):
        from django.contrib.auth import get_user_model
        from django.db import transaction

        from stapel_core.django.jwt.utils import _create_users_from_token, shadow_rekey

        if not _create_users_from_token():
            raise CommandError(
                "rekey_shadow_user runs only in consumer mode "
                "(JWT_CREATE_USERS_FROM_TOKEN=True); here the user table is "
                "the account store."
            )

        User = get_user_model()
        manager = User._default_manager
        old = manager.filter(pk=old_id).first()
        if old is None:
            raise CommandError(f"no user row with id {old_id}")
        if str(old.pk) == str(new_id):
            raise CommandError("old and new id are the same")
        if manager.filter(pk=new_id).exists():
            raise CommandError(f"a user row with id {new_id} already exists")

        counts = _cascade_counts(old, manager.db)
        header = "APPLY" if apply else "DRY RUN"
        self.stdout.write(f"{header}: move user {old.pk} -> {new_id}")
        self.stdout.write("rows deleted with the old row:")
        for label, n in counts.items():
            self.stdout.write(f"  {label}: {n}")
        if not apply:
            self.stdout.write("nothing written; re-run with --apply")
            return

        concrete = {
            f.attname: getattr(old, f.attname)
            for f in User._meta.concrete_fields
            if not f.primary_key
        }
        group_ids = list(old.groups.values_list("pk", flat=True))
        permission_ids = list(old.user_permissions.values_list("pk", flat=True))

        with transaction.atomic(using=manager.db), shadow_rekey(old.pk):
            old.delete()
            moved = User(pk=new_id, **concrete)
            moved.save(force_insert=True, using=manager.db)
            moved.groups.set(group_ids)
            moved.user_permissions.set(permission_ids)

        self.stdout.write(f"moved user {old_id} -> {new_id}")
