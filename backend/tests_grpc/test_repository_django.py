"""Teste DjangoRepository sur les VRAIS modèles (base de test créée par pytest-django)."""
import pytest

from grpc_service import ingest
from grpc_service.repository import DjangoRepository, _model

pytestmark = pytest.mark.django_db
TS = "2026-11-29T10:00:00+00:00"


@pytest.fixture
def data():
    Clinic, Medication, Stock = _model("Clinic"), _model("Medication"), _model("MedicationStock")
    clinic = Clinic.objects.create(code="TUN01", name="Clinique test", governorate="Tunis",
                                   clinic_type="CNAM_POLYCLINIC")
    med = Medication.objects.create(code="MED01", dci_name="Metformine", therapeutic_class="DIABETES")
    Medication.objects.create(code="MED02", dci_name="Insuline", therapeutic_class="DIABETES")  # sans stock
    Stock.objects.create(clinic=clinic, medication=med, quantity_on_hand=8,
                         daily_quota_limit=50, avg_daily_dispensation_14d=4.0)
    return DjangoRepository()


def test_record_creates_event_with_stock_after_and_decrements(data):
    after = data.record_dispensation("TUN01", "MED01", 3, ingest.parse_timestamp(TS))
    assert after == 5
    ev = _model("DispensationEvent").objects.get()
    assert (ev.units_dispensed, ev.stock_after, ev.ingestion_protocol) == (3, 5, "gRPC")
    assert _model("MedicationStock").objects.get().quantity_on_hand == 5


def test_over_stock_event_keeps_units_and_stock_stops_at_zero(data):
    data.record_dispensation("TUN01", "MED01", 20, ingest.parse_timestamp(TS))
    ev = _model("DispensationEvent").objects.get()
    assert (ev.units_dispensed, ev.stock_after) == (20, 0)
    assert _model("MedicationStock").objects.get().quantity_on_hand == 0


def test_unknown_codes_and_missing_stock_raise_and_store_nothing(data):
    at = ingest.parse_timestamp(TS)
    with pytest.raises(ingest.UnknownClinic):
        data.record_dispensation("XXX", "MED01", 1, at)
    with pytest.raises(ingest.UnknownMedication):
        data.record_dispensation("TUN01", "MEDXX", 1, at)
    with pytest.raises(ingest.UnknownStock):
        data.record_dispensation("TUN01", "MED02", 1, at)
    assert _model("DispensationEvent").objects.count() == 0


def test_snapshot_and_list_codes(data):
    assert data.get_stock_snapshot("TUN01", "MED01") == (8, 4.0)
    clinics, meds = data.list_codes()
    assert clinics == ["TUN01"] and sorted(meds) == ["MED01", "MED02"]
