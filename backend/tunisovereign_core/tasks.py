"""Tâches Celery (travail en arrière-plan) — T02.

À QUOI SERT CE FICHIER (côté métier)
    En plus des alertes déclenchées en direct par le ML, la CNAM veut un contrôle
    régulier : toutes les heures, on repère les stocks qui vont tomber en rupture
    dans moins de 5 jours (seuil CRITICAL de la Table 2 du sujet). Ce contrôle tourne
    en arrière-plan, sans ralentir les utilisateurs de l'API.

QUI LANCE QUOI
    - celery-beat (l'horloge)   : déclenche scheduled_stock_audit selon
                                  settings.CELERY_BEAT_SCHEDULE (toutes les heures).
    - celery-worker (l'ouvrier) : exécute réellement la tâche.
    Les deux tournent dans leurs propres conteneurs (docker-compose.yml).

LIAISONS AVEC LES AUTRES FICHIERS
    - config/celery.py   : l'application Celery qui découvre ce fichier (autodiscover_tasks).
    - settings.py        : CELERY_BEAT_SCHEDULE (fréquence) et CELERY_BROKER_URL (Redis).
    - models.py          : MedicationStock, les stocks contrôlés.
    - api_rest.py        : même règle « critique » que l'endpoint REST /stocks/?critical=true.
    - agent (P4, T19)    : à brancher ici, pour lancer un transfert sur chaque stock critique.
    - tests/test_events.py : vérifie que seuls les stocks sous 5 jours sont listés.
"""
import logging

from celery import shared_task
from django.db.models import F

from .models import MedicationStock

logger = logging.getLogger(__name__)

CRITICAL_RUNWAY_DAYS = 5  # Table 2 du sujet : moins de 5 jours de stock = CRITICAL


def critical_stocks():
    """Stocks à moins de 5 jours de rupture au rythme des 14 derniers jours.

    Exemple : 20 boîtes en stock et 10 boîtes délivrées par jour -> 2 jours -> critique.
    - F("avg_daily_dispensation_14d") compare à une AUTRE colonne, calculé par PostgreSQL.
    - select_related : JOIN vers clinique et médicament, pour éviter le N+1 (comme en T01).
    """
    return (MedicationStock.objects
            .select_related("clinic", "medication")
            .filter(avg_daily_dispensation_14d__gt=0,
                    quantity_on_hand__lt=CRITICAL_RUNWAY_DAYS * F("avg_daily_dispensation_14d"))
            .order_by("clinic__code", "medication__code"))


@shared_task  # « cette fonction est une tâche Celery » : exécutable par le worker
def scheduled_stock_audit():
    """Audit planifié (lancé par celery-beat) : liste les stocks sur le point de manquer.

    Point d'accroche pour l'agent (P4, T19) : quand agent/graph.py existera, appeler ici
    run_agent("SCHEDULED_AUDIT") pour chaque stock critique, afin qu'il propose un transfert.
    """
    found = [{"clinic": s.clinic.code, "medication": s.medication.code, "runway_days": s.runway_days}
             for s in critical_stocks()]
    logger.info("Scheduled stock audit: %d critical stock(s) %s", len(found), found)
    return found
