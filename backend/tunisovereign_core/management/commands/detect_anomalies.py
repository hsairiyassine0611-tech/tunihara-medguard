"""T14 — Lance le détecteur sur les dispensations déjà en base (rejeu, rattrapage, démonstration).

Usage :
  python manage.py detect_anomalies                     # les 2 derniers jours
  python manage.py detect_anomalies --since 2026-11-01  # à partir d'une date
  python manage.py detect_anomalies --all               # tout l'historique
"""
from datetime import date, timedelta, timezone

from django.core.management.base import BaseCommand
from django.db.models import Max, Min

from backend.tunisovereign_core.ml_anomaly import evaluate_period, reset_isolation_forest_cache
from backend.tunisovereign_core.models import AnomalyAndForecastEvent, DispensationEvent


class Command(BaseCommand):
    help = "Évalue les dispensations en base et crée les AnomalyAndForecastEvent (z-score 14 j, runway, IsolationForest)."

    def add_arguments(self, parser):
        parser.add_argument("--since", default="", help="premier jour AAAA-MM-JJ")
        parser.add_argument("--days", type=int, default=2, help="nombre de jours si --since est absent")
        parser.add_argument("--all", action="store_true", help="tout l'historique en base")

    def handle(self, *args, **opts):
        bounds = DispensationEvent.objects.aggregate(first=Min("timestamp"), last=Max("timestamp"))
        if bounds["last"] is None:
            self.stdout.write("Aucune dispensation en base.")
            return
        last = bounds["last"].astimezone(timezone.utc).date()
        if opts["all"]:
            first = bounds["first"].astimezone(timezone.utc).date()
        elif opts["since"]:
            first = date.fromisoformat(opts["since"])
        else:
            first = max(last - timedelta(days=opts["days"] - 1), bounds["first"].astimezone(timezone.utc).date())

        reset_isolation_forest_cache()
        result = evaluate_period(first, last)
        by_sev = {}
        for a in result.anomalies:
            by_sev[a.severity] = by_sev.get(a.severity, 0) + 1
        self.stdout.write(f"Période évaluée : {first} -> {last}")
        self.stdout.write(f"Anomalies créées ou mises à jour : {len(result.anomalies)} (nouvelles : {result.created}) "
                          + " ".join(f"{k}={v}" for k, v in sorted(by_sev.items())))
        self.stdout.write(f"Total en base : {AnomalyAndForecastEvent.objects.count()}")
        for a in sorted(result.critical, key=lambda a: -a.z_score)[:10]:
            runway = f"{a.stock_runway_days:.1f} j" if a.stock_runway_days is not None else "?"
            self.stdout.write(self.style.WARNING(
                f"  CRITICAL {a.anomaly_type:<22} {a.clinic.code:<12} {a.medication.code:<8} "
                f"z={a.z_score:5.2f} runway={runway} IF={a.isolation_forest_score:+.3f} "
                f"le {a.detected_at.astimezone(timezone.utc):%Y-%m-%d}"))
