from django.apps import AppConfig


class TunisovereignCoreConfig(AppConfig):
    name = "backend.tunisovereign_core"
    label = "tunisovereign_core"
    verbose_name = "Tunihara-MedGuard"

    def ready(self):
        from .n8n_boundary import connect_n8n_signals

        connect_n8n_signals()
