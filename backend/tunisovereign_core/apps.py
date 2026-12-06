from django.apps import AppConfig


class TunisovereignCoreConfig(AppConfig):
    name = "backend.tunisovereign_core"
    label = "tunisovereign_core"
    verbose_name = "Tunihara-MedGuard"

    def ready(self):
        """Appelée UNE fois par Django quand l'application est prête (T02).

        Branche le « gardien » (signaux post_save) sur les alertes, les exécutions de
        l'agent et les reçus blockchain : sans cet appel, aucune notification temps réel
        ne partirait vers /events/. Voir events.py -> connect_signals().
        """
        from .events import connect_signals  # import ici : les modèles doivent être chargés

        connect_signals()

        from .n8n_boundary import connect_n8n_signals

        connect_n8n_signals()

        # T14 : détection ML des dispensations REST/admin + enregistrement des tâches Celery du détecteur
        from . import ml_anomaly, ml_tasks  # noqa: F401

        ml_anomaly.connect_signals()
