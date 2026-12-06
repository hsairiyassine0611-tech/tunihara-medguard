"""Tâches Celery du détecteur (T14). `shared_task` : elles s'enregistrent sur l'application Celery
du projet dès qu'elle existe (T02, P1), sans dépendre de sa configuration ici.

    evaluate_keys_task.delay([["TUN-CNAM-01", "MET-850", "2026-12-03"], ...])   # évaluation différée
    daily_ml_audit.delay()          # à planifier dans celery-beat, ex. chaque nuit à 01:00 (Africa/Tunis)
"""
from datetime import date, datetime, timedelta, timezone

from celery import shared_task


@shared_task(name="medguard.ml.evaluate_keys")
def evaluate_keys_task(keys):
    """keys : liste de [clinic_code, medication_code, "AAAA-MM-JJ"] (JSON, donc dates en texte)."""
    from .ml_anomaly import evaluate_keys

    result = evaluate_keys((c, m, date.fromisoformat(d)) for c, m, d in keys)
    return {"anomalies": len(result.anomalies), "created": result.created, "critical": len(result.critical)}


@shared_task(name="medguard.ml.daily_audit")
def daily_ml_audit(days: int = 1):
    """Réévalue les `days` derniers jours (rattrape ce qu'un flux interrompu n'aurait pas évalué)."""
    from .ml_anomaly import evaluate_period

    today = datetime.now(timezone.utc).date()
    result = evaluate_period(today - timedelta(days=days), today)
    return {"anomalies": len(result.anomalies), "created": result.created, "critical": len(result.critical)}
