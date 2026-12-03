from django.apps import AppConfig


class TunisovereignCoreConfig(AppConfig):
    name = "backend.tunisovereign_core"
    label = "tunisovereign_core"
    verbose_name = "Tunihara-MedGuard"

    def ready(self):
        # T14 : détection ML des dispensations REST/admin + enregistrement des tâches Celery du détecteur
        from . import ml_anomaly, ml_tasks  # noqa: F401

        ml_anomaly.connect_signals()
