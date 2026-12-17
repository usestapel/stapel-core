from django.db import migrations, models


class Migration(migrations.Migration):
    """Additive: a new, empty table. The event table is not touched and no
    existing event is backfilled — rows stored before this migration keep
    whatever duplicates they already have."""

    dependencies = [
        ("stapel_eventstore", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="EventIdClaim",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("stream", models.CharField(max_length=255)),
                ("source", models.CharField(max_length=255)),
                ("event_id", models.CharField(max_length=255)),
                ("claimed_at", models.DateTimeField()),
            ],
            options={
                "indexes": [
                    models.Index(fields=["claimed_at"], name="evt_claim_at_idx"),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("stream", "source", "event_id"),
                        name="evt_claim_key_uniq",
                    ),
                ],
            },
        ),
    ]
