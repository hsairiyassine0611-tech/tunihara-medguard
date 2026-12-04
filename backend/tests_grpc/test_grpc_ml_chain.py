"""T14 de bout en bout : simulateur -> vrai serveur gRPC -> PostgreSQL -> détecteur ML -> IngestAck.

Le serveur tourne dans d'autres threads (donc d'autres connexions) : il faut une base « transactionnelle ».
"""
from datetime import date, datetime, timedelta, timezone

import grpc
import pytest

from backend.tunisovereign_core import ml_anomaly
from backend.tunisovereign_core.models import AnomalyAndForecastEvent, DispensationEvent
from grpc_service.repository import DjangoRepository, _model

SECRET = b"secret-de-test"
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def chain():
    from django.db import close_old_connections

    from grpc_service import tunihara_pb2_grpc as pb2_grpc
    from grpc_service.server import build_server

    Clinic, Medication, Stock = _model("Clinic"), _model("Medication"), _model("MedicationStock")
    clinic = Clinic.objects.create(code="KAS-HR-01", name="Kasserine", governorate="Kasserine",
                                   clinic_type="REGIONAL_HOSPITAL")
    med = Medication.objects.create(code="INS-GLA", dci_name="Insuline", therapeutic_class="DIABETES")
    Stock.objects.create(clinic=clinic, medication=med, quantity_on_hand=10_000, daily_quota_limit=40)
    ml_anomaly.reset_isolation_forest_cache()

    server, port = build_server(DjangoRepository(), SECRET, address="localhost:0",
                                close_connections=close_old_connections,
                                on_batch_events=ml_anomaly.grpc_batch_hook)
    server.start()
    channel = grpc.insecure_channel(f"localhost:{port}")
    yield pb2_grpc.MedGuardServiceStub(channel)
    channel.close()
    server.stop(0)


def rows(daily_units, start=date(2026, 11, 1)):
    out = []
    for i, units in enumerate(daily_units):
        ts = datetime(start.year, start.month, start.day, 9, tzinfo=timezone.utc) + timedelta(days=i)
        out.append({"clinic_code": "KAS-HR-01", "medication_code": "INS-GLA", "units_dispensed": units,
                    "iso_timestamp": ts.isoformat()})
    return out


def test_injected_spike_through_grpc_creates_critical_anomaly(chain, monkeypatch):
    monkeypatch.setenv("MEDGUARD_AGENT_TRIGGER", "0")   # T14 seul ; la suite T16 est dans test_grpc_agent_chain.py
    from simulator.realistic_simulator import rows_to_packets

    history = [18, 22] * 7
    ack = chain.StreamDispensation(rows_to_packets(rows(history), SECRET))
    assert (ack.accepted_count, ack.anomaly_triggered) == (14, False)

    ack = chain.StreamDispensation(rows_to_packets(rows([40], start=date(2026, 11, 15)), SECRET))
    assert ack.accepted_count == 1
    assert ack.anomaly_triggered is True
    assert ack.agent_thread_id == ""                      # agent coupé
    anomaly = AnomalyAndForecastEvent.objects.get()
    assert (anomaly.anomaly_type, anomaly.severity) == ("HOARDING", "CRITICAL")
    assert anomaly.z_score == pytest.approx(20 / 20 ** 0.5, abs=1e-3)   # plancher √20 : z ≈ 4,47
    assert DispensationEvent.objects.count() == 15
