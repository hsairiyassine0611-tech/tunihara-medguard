"""Détecteur d'anomalies Tunihara-MedGuard (T14) : liaison avec la base Django.

Contrat (docs/PLAN.md § 3) :
    evaluate_dispensation(event: DispensationEvent) -> AnomalyAndForecastEvent | None

Ce que fait une évaluation, pour un couple (clinique, médicament) et un jour :
  1. relit en base les dispensations des 21 jours précédents (même médicament, même gouvernorat) ;
  2. calcule les variables journalières (ml/features.py) : z-score sur la moyenne mobile 14 j, runway,
     doubles dispensations, nombre de cliniques du gouvernorat en hausse ;
  3. applique les règles du sujet (ml/detector.py) : LOW ≤ 1,8σ, MEDIUM 1,8 à 3σ, CRITICAL > 3σ,
     runway < 5 j -> CRITICAL ; et calcule le score IsolationForest (second avis) ;
  4. crée ou met à jour un AnomalyAndForecastEvent par type et par jour (pas de doublon) ;
  5. met à jour MedicationStock.avg_daily_dispensation_14d.

Déclenchement :
  - gRPC (chemin principal) : à la fin de chaque flux, `grpc_batch_hook` évalue les couples reçus ;
  - REST / admin : signal post_save sur DispensationEvent (connect_signals, appelé par apps.py) ;
  - Celery : tâches de ml_tasks.py (évaluation différée et audit planifié).

Ce module reste importable SANS Django configuré (le dashboard importe TunisianTelemetryAnomalyEngine) :
les modèles sont importés à l'intérieur des fonctions.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from .ml import detector as det
from .ml.features import (
    EVENT_COLUMNS,
    aggregate_daily,
    compute_features,
    events_frame,
    forecast_next_24h,
)

log = logging.getLogger("medguard.ml")

HISTORY_DAYS = 35                       # jours relus avant le jour évalué (14 j de moyenne + 28 j pour le rythme hebdomadaire)
IFOREST_TRAINING_DAYS = 90
IFOREST_MIN_ROWS = 60                   # en dessous, pas assez d'historique : score 0
IFOREST_REFRESH_SECONDS = 600
IFOREST_CONTAMINATION = 0.01           # ≈ part attendue de jours anormaux (voir docs/metrics)

Key = tuple  # (clinic_code, medication_code, jour UTC)


@dataclass
class EvaluationResult:
    """Résultat d'une évaluation. `primary[key]` : l'anomalie principale du couple ce jour-là."""
    anomalies: list = field(default_factory=list)      # tous les événements créés ou mis à jour
    primary: dict = field(default_factory=dict)        # key -> AnomalyAndForecastEvent
    created: int = 0

    @property
    def critical(self) -> list:
        return [a for a in self.primary.values() if a.severity == det.CRITICAL]


# ------------------------------------------------------------------ outils
def utc_day(ts: datetime) -> date:
    return ts.astimezone(timezone.utc).date()


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)


def _none_if_nan(value):
    return None if value is None or pd.isna(value) else float(value)


def _load_events(first_day: date, last_day: date, governorates=None, medication_codes=None) -> pd.DataFrame:
    from .models import DispensationEvent

    start, _ = _day_bounds(first_day)
    _, end = _day_bounds(last_day)
    qs = DispensationEvent.objects.filter(timestamp__gte=start, timestamp__lt=end)
    if governorates is not None:
        qs = qs.filter(clinic__governorate__in=governorates)
    if medication_codes is not None:
        qs = qs.filter(medication__code__in=medication_codes)
    rows = list(qs.values_list("clinic__code", "clinic__governorate", "medication__code",
                               "timestamp", "units_dispensed", "stock_after"))
    if not rows:
        return pd.DataFrame(columns=EVENT_COLUMNS + ["day"])
    return events_frame(pd.DataFrame(rows, columns=EVENT_COLUMNS))


def _quotas(clinic_codes=None, medication_codes=None) -> dict:
    from .models import MedicationStock

    qs = MedicationStock.objects.all()
    if clinic_codes is not None:
        qs = qs.filter(clinic__code__in=clinic_codes)
    if medication_codes is not None:
        qs = qs.filter(medication__code__in=medication_codes)
    return {(c, m): q for c, m, q in qs.values_list("clinic__code", "medication__code", "daily_quota_limit")}


def build_features(events: pd.DataFrame, quotas: dict) -> pd.DataFrame:
    if events.empty:
        return pd.DataFrame()
    return compute_features(aggregate_daily(events), quotas=quotas)


# ------------------------------------------------------------------ IsolationForest (cache par processus)
_iforest_lock = threading.Lock()
_iforest_cache: dict = {"scorer": None, "trained_at": 0.0, "until": None}


def get_isolation_forest(until_day: date | None = None):
    """Modèle entraîné sur les 90 derniers jours en base, réentraîné toutes les 10 minutes.

    Retourne None s'il n'y a pas encore assez d'historique (le score vaudra alors 0).
    """
    until_day = until_day or datetime.now(timezone.utc).date()
    with _iforest_lock:
        cached = _iforest_cache["scorer"]
        fresh = time.monotonic() - _iforest_cache["trained_at"] < IFOREST_REFRESH_SECONDS
        if cached is not None and fresh and _iforest_cache["until"] and _iforest_cache["until"] >= until_day:
            return cached
        events = _load_events(until_day - timedelta(days=IFOREST_TRAINING_DAYS), until_day)
        feats = build_features(events, _quotas())
        training = feats[feats["history_ok"]] if not feats.empty else feats
        if len(training) < IFOREST_MIN_ROWS:
            return None
        scorer = det.IsolationForestScorer(contamination=IFOREST_CONTAMINATION).fit(training)
        _iforest_cache.update(scorer=scorer, trained_at=time.monotonic(), until=until_day)
        log.info("IsolationForest entraîné sur %d jours-couples", len(training))
        return scorer


def reset_isolation_forest_cache() -> None:
    with _iforest_lock:
        _iforest_cache.update(scorer=None, trained_at=0.0, until=None)


# ------------------------------------------------------------------ évaluation
def _upsert(clinic, medication, finding: det.Finding, row, detected_at: datetime, iforest_score: float):
    """Une anomalie au plus par (clinique, médicament, type, jour) : on la crée ou on l'aggrave."""
    from .models import AnomalyAndForecastEvent

    day_start, day_end = _day_bounds(row["day"])
    runway = _none_if_nan(row["runway_days"])
    stock_end = _none_if_nan(row["stock_end"]) or 0.0
    values = {
        "severity": finding.severity,
        "z_score": float(row["z_score"]),
        "isolation_forest_score": round(float(iforest_score), 4),
        "stock_runway_days": round(runway, 2) if runway is not None else None,
        "forecasted_deficit_24h": round(max(0.0, forecast_next_24h(row["units"], row["avg_14d"]) - stock_end), 2),
    }
    existing = (AnomalyAndForecastEvent.objects
                .filter(clinic=clinic, medication=medication, anomaly_type=finding.anomaly_type,
                        detected_at__gte=day_start, detected_at__lt=day_end)
                .order_by("pk").first())
    if existing is None:
        anomaly = AnomalyAndForecastEvent.objects.create(
            clinic=clinic, medication=medication, anomaly_type=finding.anomaly_type, **values)
        # detected_at = moment de la dernière dispensation du jour (et non l'heure du calcul), pour qu'un
        # historique rejoué par le simulateur garde ses vraies dates. auto_now_add impose un update().
        AnomalyAndForecastEvent.objects.filter(pk=anomaly.pk).update(detected_at=detected_at)
        anomaly.detected_at = detected_at
        return anomaly, True
    if det.SEVERITY_RANK[existing.severity] > det.SEVERITY_RANK[finding.severity]:
        values["severity"] = existing.severity        # une anomalie ne redescend jamais de sévérité
    changed = [k for k, v in values.items() if getattr(existing, k) != v]
    if changed:
        for k in changed:
            setattr(existing, k, values[k])
        existing.save(update_fields=changed)
    return existing, False


def evaluate_keys(keys) -> EvaluationResult:
    """Évalue des couples (clinic_code, medication_code, jour UTC) et enregistre les anomalies."""
    from .models import Clinic, Medication, MedicationStock

    keys = {(c, m, d) for c, m, d in keys}
    result = EvaluationResult()
    if not keys:
        return result
    clinics = {c.code: c for c in Clinic.objects.filter(code__in={k[0] for k in keys})}
    meds = {m.code: m for m in Medication.objects.filter(code__in={k[1] for k in keys})}
    governorates = {c.governorate for c in clinics.values()}
    days = {k[2] for k in keys}
    first_day, last_day = min(days) - timedelta(days=HISTORY_DAYS), max(days)

    events = _load_events(first_day, last_day, governorates, set(meds))
    feats = build_features(events, _quotas(medication_codes=set(meds)))
    if feats.empty:
        return result
    scorer = get_isolation_forest(last_day)
    feats["iforest_score"] = scorer.score(feats) if scorer is not None else 0.0
    feats = feats.set_index(["clinic_code", "medication_code", "day"], drop=False).sort_index()
    last_ts = events.groupby(["clinic_code", "medication_code", "day"])["timestamp"].max()

    for key in sorted(keys):
        clinic_code, med_code, day = key
        if clinic_code not in clinics or med_code not in meds or key not in feats.index:
            continue
        row = feats.loc[key]
        findings = det.classify_row(row)
        detected_at = last_ts.get(key)
        detected_at = detected_at.to_pydatetime() if detected_at is not None else _day_bounds(day)[1] - timedelta(seconds=1)
        for i, finding in enumerate(findings):
            anomaly, created = _upsert(clinics[clinic_code], meds[med_code], finding, row, detected_at,
                                       row["iforest_score"])
            result.anomalies.append(anomaly)
            result.created += int(created)
            if i == 0:
                result.primary[key] = anomaly

    # Moyenne mobile 14 j du dernier jour connu de chaque couple -> MedicationStock (utilisée par le runway)
    for clinic_code, med_code in {(k[0], k[1]) for k in keys}:
        if clinic_code not in clinics or med_code not in meds:
            continue
        pair = feats[(feats["clinic_code"] == clinic_code) & (feats["medication_code"] == med_code)]
        if pair.empty:
            continue
        avg = round(float(pair.iloc[-1]["avg_14d"]), 2)
        MedicationStock.objects.filter(clinic=clinics[clinic_code], medication=meds[med_code]) \
            .exclude(avg_daily_dispensation_14d=avg).update(avg_daily_dispensation_14d=avg)
    return result


def evaluate_dispensation(event) -> "AnomalyAndForecastEvent | None":
    """Contrat P3 -> P4/gRPC : évalue le jour de cette dispensation.

    Retourne l'anomalie principale (la plus grave) du couple (clinique, médicament) ce jour-là,
    ou None si le jour est normal (LOW : rien n'est enregistré).
    """
    key = (event.clinic.code, event.medication.code, utc_day(event.timestamp))
    return evaluate_keys([key]).primary.get(key)


def evaluate_period(first_day: date, last_day: date) -> EvaluationResult:
    """Évalue tous les couples ayant des dispensations entre deux jours (rejeu, audit planifié)."""
    events = _load_events(first_day, last_day)
    if events.empty:
        return EvaluationResult()
    keys = set(map(tuple, events[["clinic_code", "medication_code", "day"]].drop_duplicates().to_numpy()))
    return evaluate_keys(keys)


# ------------------------------------------------------------------ déclencheurs
def grpc_batch_hook(keys) -> tuple[bool, str]:
    """Appelé par le serveur gRPC à la fin d'un flux StreamDispensation.

    Retourne (anomaly_triggered, agent_thread_id), recopiés dans IngestAck.
    agent_thread_id = thread de l'agent T19 lancé sur l'anomalie CRITICAL la plus urgente, ou "" (T16 :
    grpc_service/agent_bridge.py).
    Une erreur du ML ne doit jamais faire échouer l'ingestion : elle est journalisée.
    """
    from django.db import close_old_connections

    from grpc_service import agent_bridge

    try:
        result = evaluate_keys(keys)
    except Exception:   # noqa: BLE001 — l'ingestion est déjà en base, on ne la remet pas en cause
        log.exception("échec de l'évaluation ML après un flux gRPC")
        return False, ""
    finally:
        close_old_connections()
    critical = result.critical
    if critical:
        shown = ", ".join(f"{a.anomaly_type}#{a.pk}" for a in critical[:10])
        log.warning("%d anomalie(s) CRITICAL après le flux : %s%s", len(critical), shown,
                    " …" if len(critical) > 10 else "")
    return bool(critical), agent_bridge.on_critical_anomalies(critical)


def _on_dispensation_saved(sender, instance, created, **kwargs):
    """REST / admin : évalue la dispensation après le commit. gRPC est évalué par lot (grpc_batch_hook)."""
    from django.db import transaction

    if not created or instance.ingestion_protocol == sender.Protocol.GRPC:
        return

    def run():
        try:
            evaluate_dispensation(instance)
        except Exception:  # noqa: BLE001
            log.exception("échec de l'évaluation ML de la dispensation %s", instance.pk)

    transaction.on_commit(run)


def connect_signals() -> None:
    from django.db.models.signals import post_save

    from .models import DispensationEvent

    post_save.connect(_on_dispensation_saved, sender=DispensationEvent, dispatch_uid="medguard_ml_on_dispensation")


# ------------------------------------------------------------------ compatibilité dashboard (template)
class TunisianTelemetryAnomalyEngine:
    """Interface du template conservée pour dashboard/streamlit_command_center.py.

    `fit_and_evaluate_synthetic_benchmark()` renvoie toujours les mêmes clés, mais calculées sur le
    scénario Track 5 (T13) avec le vrai détecteur, au lieu des données agricoles du template.
    """

    def __init__(self, contamination: float = IFOREST_CONTAMINATION, random_state: int = 42):
        self.contamination = contamination
        self.random_state = random_state

    def fit_and_evaluate_synthetic_benchmark(self, n_samples: int = 500) -> dict:
        from simulator.scenario import ScenarioConfig, build_scenario

        from .ml.evaluation import compute_metrics, predict_scenario

        days = max(45, min(120, n_samples // 8))
        pred = predict_scenario(build_scenario(ScenarioConfig(seed=self.random_state, days=days)),
                                contamination=self.contamination)
        metrics = compute_metrics(pred)
        rules = metrics["binary"]["rules"]
        return {
            "samples": metrics["evaluated_days"],
            "injected_anomalies": metrics["true_anomalies"],
            "detected_anomalies": rules["tp"] + rules["fp"],
            "precision": rules["precision"],
            "recall": rules["recall"],
            "f1_score": rules["f1"],
        }
