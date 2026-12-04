"""Analyse rapide des dispensations en base (version corrigée du script T14 d'origine).

Le script d'origine lisait la table `dispensation_events` avec psycopg2 et une colonne `quantity` :
ni la table (Django la nomme `tunisovereign_core_dispensationevent`), ni la colonne (`units_dispensed`),
ni psycopg2 (le projet utilise psycopg 3) n'existaient, et le seuil était global (moyenne + 3σ sur tout).
Il passe maintenant par l'ORM Django et par le vrai détecteur (z-score sur la moyenne mobile 14 j
par clinique et médicament, runway, IsolationForest). Il n'écrit rien en base.

Usage : python -m simulator.anomaly_detector
Pour enregistrer les anomalies : python manage.py detect_anomalies
"""
import os


def load_events_from_db():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django
    django.setup()
    from datetime import date

    from backend.tunisovereign_core import ml_anomaly

    return ml_anomaly._load_events(date(2000, 1, 1), date(2100, 1, 1)), ml_anomaly._quotas()


def detect_anomalies(events, quotas=None):
    from backend.tunisovereign_core.ml import detector as det
    from backend.tunisovereign_core.ml.features import aggregate_daily, compute_features

    if events.empty:
        print("[ANALYTICS] Aucune dispensation en base.")
        return events
    feats = det.apply_rules(compute_features(aggregate_daily(events), quotas=quotas))
    flagged = feats[feats["pred_type"] != det.NONE]
    print(f"[ANALYTICS] Dispensations analysées : {len(events)} ({len(feats)} jours clinique x médicament)")
    print(f"[ANALYTICS] Jours anormaux détectés : {len(flagged)}")
    for (sev, typ), n in flagged.groupby(["pred_severity", "pred_type"]).size().items():
        print(f"            {sev:<8} {typ:<24} {n}")
    return flagged


if __name__ == "__main__":
    try:
        data, quotas = load_events_from_db()
        detect_anomalies(data, quotas)
    except Exception as e:
        print(f"Erreur lors de la detection : {e}")
