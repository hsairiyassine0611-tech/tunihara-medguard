import pytest
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from backend.tunisovereign_core.models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    Clinic,
    Medication,
    MedicationStock,
    StakeholderUser,
    TransferOrder,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def seeded(monkeypatch):
    monkeypatch.setenv("DEMO_USER_PASSWORD", "test-only-pass")
    call_command("seed_medguard")


def client_for(username):
    c = APIClient()
    c.force_authenticate(StakeholderUser.objects.get(username=username))
    return c


def test_unauthenticated_is_401():
    assert APIClient().get("/api/v1/clinics/").status_code == 401


def test_clinics_filter_by_governorate():
    r = client_for("pharmacien_tunis").get("/api/v1/clinics/?governorate=Sfax")
    assert r.status_code == 200
    assert {c["governorate"] for c in r.json()["results"]} == {"Sfax"} and r.json()["count"] == 2


def test_invalid_filter_value_is_400():
    assert client_for("pharmacien_tunis").get("/api/v1/clinics/?governorate=Paris").status_code == 400


def test_only_admin_can_create_reference_data():
    payload = {"code": "BIZ-HR-01", "name": "Hôpital de Bizerte", "governorate": "Bizerte",
               "clinic_type": "REGIONAL_HOSPITAL"}
    assert client_for("pharmacien_tunis").post("/api/v1/clinics/", payload, format="json").status_code == 403
    assert client_for("admin_national").post("/api/v1/clinics/", payload, format="json").status_code == 201


def test_pharmacist_cannot_read_anomalies_but_auditor_can():
    assert client_for("pharmacien_tunis").get("/api/v1/anomalies/").status_code == 403
    assert client_for("auditeur_sfax").get("/api/v1/anomalies/").status_code == 200


def test_critical_stock_filter_returns_runway_below_5_days():
    stock = MedicationStock.objects.first()
    stock.quantity_on_hand, stock.avg_daily_dispensation_14d = 20, 10.0  # 2 days left
    stock.save()
    r = client_for("auditeur_sfax").get("/api/v1/stocks/?critical=true")
    assert r.status_code == 200
    assert stock.id in [s["id"] for s in r.json()["results"]]
    assert all(s["runway_days"] < 5 for s in r.json()["results"])


def test_dispensation_decrements_stock_and_rejects_overselling():
    c = client_for("pharmacien_tunis")
    stock = MedicationStock.objects.get(clinic__code="TUN-CNAM-01", medication__code="MET-850")
    before = stock.quantity_on_hand
    r = c.post("/api/v1/dispensations/", {"medication": stock.medication_id, "units_dispensed": 3,
                                          "timestamp": timezone.now().isoformat()}, format="json")
    assert r.status_code == 201 and r.json()["stock_after"] == before - 3 and r.json()["ingestion_protocol"] == "REST"
    r = c.post("/api/v1/dispensations/", {"medication": stock.medication_id, "units_dispensed": before + 1,
                                          "timestamp": timezone.now().isoformat()}, format="json")
    assert r.status_code == 400 and "units_dispensed" in r.json()


def test_pharmacist_cannot_dispense_for_another_clinic():
    other = Clinic.objects.get(code="SFX-HR-01")
    r = client_for("pharmacien_tunis").post("/api/v1/dispensations/", {
        "clinic": str(other.id), "medication": Medication.objects.first().id, "units_dispensed": 1,
        "timestamp": timezone.now().isoformat()}, format="json")
    assert r.status_code == 400 and "clinic" in r.json()


def test_dispensations_are_append_only():
    assert client_for("admin_national").delete("/api/v1/dispensations/1/").status_code == 405


def test_transfer_approval_admin_only_and_not_twice():
    execution = AgentLoopExecution.objects.create(thread_id="t-1", trigger_source="GRPC_ANOMALY",
                                                  final_recommendation="", confidence_score=0.9)
    order = TransferOrder.objects.create(agent_execution=execution, medication=Medication.objects.first(),
                                         from_clinic=Clinic.objects.get(code="SFX-HR-01"),
                                         to_clinic=Clinic.objects.get(code="KAS-HR-01"), quantity=40)
    url = f"/api/v1/transfer-orders/{order.id}/approve/"
    assert client_for("auditeur_sfax").post(url).status_code == 403
    assert client_for("admin_national").post(url).json()["status"] == "APPROVED"
    assert client_for("admin_national").post(url).status_code == 409


def test_darja_intent_queues_an_agent_run():
    r = client_for("pharmacien_tunis").post("/api/v1/darja-intent/",
                                            {"text": "ma3andich metformine, el stock bech youfa"}, format="json")
    assert r.status_code == 202
    run = AgentLoopExecution.objects.get(thread_id=r.json()["thread_id"])
    assert run.trigger_source == "DARJA_INTENT" and run.parsed_intent_json["clinic_code"] == "TUN-CNAM-01"
    assert client_for("auditeur_sfax").post("/api/v1/darja-intent/", {"text": "x"}, format="json").status_code == 403
    assert client_for("pharmacien_tunis").post("/api/v1/darja-intent/", {}, format="json").status_code == 400


def test_anomaly_filters_by_severity():
    AnomalyAndForecastEvent.objects.create(clinic=Clinic.objects.first(), medication=Medication.objects.first(),
                                           anomaly_type="EPIDEMIC_SURGE", severity="CRITICAL",
                                           z_score=3.4, isolation_forest_score=-0.2)
    r = client_for("auditeur_sfax").get("/api/v1/anomalies/?severity=CRITICAL")
    assert r.json()["count"] == 1
