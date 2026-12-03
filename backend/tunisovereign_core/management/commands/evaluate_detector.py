"""T15 — Génère le rapport Precision / Recall / F1 du détecteur dans docs/metrics/.

Usage : python manage.py evaluate_detector [--seed 42] [--days 120] [--out docs/metrics]
N'utilise pas la base : le scénario T13 est généré en mémoire, puis passe par le même code que la production.
"""
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from backend.tunisovereign_core.ml.evaluation import compute_metrics, predict_scenario, write_report
from simulator.scenario import DEFAULT_START, ScenarioConfig, build_scenario

SENSITIVITY_CONTAMINATIONS = (0.005, 0.01, 0.02, 0.04)


class Command(BaseCommand):
    help = "Évalue le détecteur d'anomalies (Precision, Recall, F1, matrices de confusion) sur le scénario T13."

    def add_arguments(self, parser):
        parser.add_argument("--seed", type=int, default=42)
        parser.add_argument("--days", type=int, default=120)
        parser.add_argument("--start", default=DEFAULT_START.isoformat())
        parser.add_argument("--contamination", type=float, default=0.01)
        parser.add_argument("--out", default=str(Path(settings.BASE_DIR) / "docs" / "metrics"))

    def handle(self, *args, **opts):
        cfg = ScenarioConfig(seed=opts["seed"], days=opts["days"], start=date.fromisoformat(opts["start"]))
        scenario = build_scenario(cfg)
        pred = predict_scenario(scenario, contamination=opts["contamination"])
        metrics = compute_metrics(pred)
        # Sensibilité d'IsolationForest à sa contamination (le z-score et les règles n'en dépendent pas)
        metrics["iforest_sensitivity"] = {
            str(c): compute_metrics(predict_scenario(scenario, contamination=c))["binary"]["iforest"]
            for c in SENSITIVITY_CONTAMINATIONS
        }
        paths = write_report(metrics, cfg, Path(opts["out"]), opts["contamination"])

        names = {"zscore": "Z-score seul", "iforest": "IsolationForest", "rules": "Détecteur complet"}
        self.stdout.write(f"{metrics['evaluated_days']} jours évalués, {metrics['true_anomalies']} anormaux")
        for key, label in names.items():
            m = metrics["binary"][key]
            self.stdout.write(f"  {label:<20} P={m['precision']:.2f}  R={m['recall']:.2f}  F1={m['f1']:.2f}")
        for t, m in metrics["per_type_rules"].items():
            self.stdout.write(f"  {t:<24} P={m['precision']:.2f}  R={m['recall']:.2f}  F1={m['f1']:.2f}  (n={m['support']})")
        for p in paths:
            self.stdout.write(self.style.SUCCESS(f"écrit : {p}"))
