"""T14 — Détecteur branché sur les vrais modèles Django (base de test pytest-django)."""
from datetime import datetime, timedelta, timezone

import pytest

from backend.tunisovereign_core import ml_anomaly
from backend.tunisovereign_core.models import (
    AnomalyAndForecastEvent,
    Clinic,
    DispensationEvent,
    Medication,
    MedicationStock,
)

pytestmark = pytest.mark.django_db
DAY0 = datetime(2026, 11, 1, 10, tzinfo=timezone.utc)
HISTORY = [10, 30] * 7        # moyenne 20, écart-type 10  ->  z = (x - 20) / 10


@pytest.fixture(autouse=True)
def fresh_model_cache():
    ml_anomaly.reset_isolation_forest_cache()
    yield
    ml_anomaly.reset_isolation_forest_cache()


@pytest.fixture
def world():
    tun1 = Clinic.objects.create(code="TUN01", name="Clinique 1", governorate="Tunis", clinic_type="CNAM_POLYCLINIC")
    tun2 = Clinic.objects.create(code="TUN02", name="Clinique 2", governorate="Tunis", clinic_type="CNAM_POLYCLINIC")
    med = Medication.objects.create(code="MED01", dci_name="Metformine", therapeutic_class="DIABETES")
    for c in (tun1, tun2):
        MedicationStock.objects.create(clinic=c, medication=med, quantity_on_hand=5000,
                                       daily_quota_limit=30, avg_daily_dispensation_14d=0)
    return tun1, tun2, med


def add_series(clinic, med, units_by_day, stock_last=None, stock=5000):
    """Une dispensation par jour (bulk_create : n'envoie pas de signal post_save)."""
    events = []
    for i, units in enumerate(units_by_day):
        stock -= units
        if stock_last is not None and i == len(units_by_day) - 1:
            stock = stock_last
        events.append(DispensationEvent(clinic=clinic, medication=med, timestamp=DAY0 + timedelta(days=i),
                                        units_dispensed=units, stock_after=max(0, stock)))
    DispensationEvent.objects.bulk_create(events)
    return events[-1]


def test_spike_creates_critical_event_with_its_zscore(world):
    tun1, tun2, med = world
    add_series(tun2, med, HISTORY + [20])
    last = add_series(tun1, med, HISTORY + [70])
    anomaly = ml_anomaly.evaluate_dispensation(last)
    assert anomaly is not None
    assert (anomaly.severity, anomaly.anomaly_type) == ("CRITICAL", "HOARDING")
    assert anomaly.z_score == pytest.approx(5.0)
    assert isinstance(anomaly.isolation_forest_score, float)
    stored = AnomalyAndForecastEvent.objects.get()
    assert stored.detected_at == DAY0 + timedelta(days=14)           # date de la dispensation, pas du calcul
    assert stored.forecasted_deficit_24h == 0.0                       # stock largement suffisant


def test_normal_day_returns_none_and_stores_nothing(world):
    tun1, _, med = world
    add_series(tun1, med, HISTORY + [21])
    event = DispensationEvent.objects.latest("timestamp")
    assert ml_anomaly.evaluate_dispensation(event) is None
    assert AnomalyAndForecastEvent.objects.count() == 0


def test_medium_band_is_recorded_as_medium(world):
    tun1, _, med = world
    add_series(tun1, med, HISTORY + [45])          # z = 2,5
    anomaly = ml_anomaly.evaluate_dispensation(DispensationEvent.objects.latest("timestamp"))
    assert anomaly.severity == "MEDIUM"


def test_two_clinics_spiking_is_an_epidemic_surge(world):
    tun1, tun2, med = world
    add_series(tun1, med, HISTORY + [70])
    add_series(tun2, med, HISTORY + [70])
    day = (DAY0 + timedelta(days=14)).date()
    result = ml_anomaly.evaluate_keys([("TUN01", "MED01", day), ("TUN02", "MED01", day)])
    assert {a.anomaly_type for a in result.primary.values()} == {"EPIDEMIC_SURGE"}
    assert len(result.critical) == 2


def test_low_stock_runway_is_critical_and_avg_14d_is_updated(world):
    tun1, _, med = world
    add_series(tun1, med, HISTORY + [20], stock_last=60)
    anomaly = ml_anomaly.evaluate_dispensation(DispensationEvent.objects.latest("timestamp"))
    assert (anomaly.anomaly_type, anomaly.severity) == ("STOCKOUT_RISK", "CRITICAL")
    assert anomaly.stock_runway_days == pytest.approx(60 / (290 / 14), abs=0.01)
    assert anomaly.forecasted_deficit_24h == 0.0
    stock = MedicationStock.objects.get(clinic=tun1, medication=med)
    assert stock.avg_daily_dispensation_14d == pytest.approx(290 / 14, abs=0.01)
    assert stock.runway_days == pytest.approx(stock.quantity_on_hand / (290 / 14), abs=0.1)


def test_no_duplicate_event_and_severity_never_goes_down(world):
    tun1, _, med = world
    add_series(tun1, med, HISTORY + [45])
    day = (DAY0 + timedelta(days=14)).date()
    first = ml_anomaly.evaluate_keys([("TUN01", "MED01", day)]).primary[("TUN01", "MED01", day)]
    assert first.severity == "MEDIUM"
    # la journée continue : une 2e dispensation fait passer le total à 65 -> z = 4,5
    DispensationEvent.objects.create(clinic=tun1, medication=med, timestamp=DAY0 + timedelta(days=14, hours=3),
                                     units_dispensed=20, stock_after=4000, ingestion_protocol="gRPC")
    again = ml_anomaly.evaluate_keys([("TUN01", "MED01", day)]).primary[("TUN01", "MED01", day)]
    assert again.pk == first.pk and again.severity == "CRITICAL"
    assert AnomalyAndForecastEvent.objects.filter(anomaly_type="HOARDING").count() == 1


def test_grpc_batch_hook_reports_critical_with_agent_disabled(world, monkeypatch):
    monkeypatch.setenv("MEDGUARD_AGENT_TRIGGER", "0")   # T14 seul ; l'agent (T16) est testé dans tests_grpc
    tun1, _, med = world
    add_series(tun1, med, HISTORY + [70])
    day = (DAY0 + timedelta(days=14)).date()
    assert ml_anomaly.grpc_batch_hook({("TUN01", "MED01", day)}) == (True, "")     # agent coupé : thread_id vide
    assert ml_anomaly.grpc_batch_hook({("TUN01", "MED01", day - timedelta(days=1))}) == (False, "")


def test_grpc_batch_hook_never_raises(world, monkeypatch):
    def boom(keys):
        raise RuntimeError("panne")
    monkeypatch.setattr(ml_anomaly, "evaluate_keys", boom)
    assert ml_anomaly.grpc_batch_hook({("TUN01", "MED01", DAY0.date())}) == (False, "")


def test_rest_dispensation_is_evaluated_by_signal(world, django_capture_on_commit_callbacks):
    tun1, _, med = world
    add_series(tun1, med, HISTORY)
    with django_capture_on_commit_callbacks(execute=True):
        DispensationEvent.objects.create(clinic=tun1, medication=med, timestamp=DAY0 + timedelta(days=14),
                                         units_dispensed=70, stock_after=4000, ingestion_protocol="REST")
    assert AnomalyAndForecastEvent.objects.filter(severity="CRITICAL").count() == 1


def test_grpc_dispensation_is_not_evaluated_one_by_one(world, django_capture_on_commit_callbacks):
    tun1, _, med = world
    add_series(tun1, med, HISTORY)
    with django_capture_on_commit_callbacks(execute=True):
        DispensationEvent.objects.create(clinic=tun1, medication=med, timestamp=DAY0 + timedelta(days=14),
                                         units_dispensed=70, stock_after=4000, ingestion_protocol="gRPC")
    assert AnomalyAndForecastEvent.objects.count() == 0      # le lot gRPC est évalué par grpc_batch_hook


def test_isolation_forest_trained_when_enough_history(world):
    tun1, tun2, med = world
    import random
    rng = random.Random(0)
    add_series(tun1, med, [rng.randint(16, 24) for _ in range(50)] + [70])
    add_series(tun2, med, [rng.randint(16, 24) for _ in range(51)])
    day = (DAY0 + timedelta(days=50)).date()
    anomaly = ml_anomaly.evaluate_keys([("TUN01", "MED01", day)]).primary[("TUN01", "MED01", day)]
    assert ml_anomaly.get_isolation_forest(day) is not None
    assert anomaly.isolation_forest_score > 0


def test_detect_anomalies_command(world, capsys):
    from django.core.management import call_command
    tun1, _, med = world
    add_series(tun1, med, HISTORY + [70])
    call_command("detect_anomalies", "--all")
    out = capsys.readouterr().out
    assert "CRITICAL HOARDING" in out
    assert AnomalyAndForecastEvent.objects.filter(severity="CRITICAL").exists()


def test_dashboard_engine_keeps_template_interface():
    metrics = ml_anomaly.TunisianTelemetryAnomalyEngine().fit_and_evaluate_synthetic_benchmark(n_samples=400)
    assert set(metrics) == {"samples", "injected_anomalies", "detected_anomalies", "precision", "recall", "f1_score"}
