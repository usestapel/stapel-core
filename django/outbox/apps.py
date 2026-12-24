from django.apps import AppConfig


class OutboxConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "stapel_core.django.outbox"
    label = "stapel_outbox"
    verbose_name = "Stapel Outbox"

    def ready(self):
        from . import checks  # noqa: F401
        from .status import register_health_check

        register_health_check()
