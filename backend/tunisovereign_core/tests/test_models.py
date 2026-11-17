import pytest
from django.core.management import call_command
from django.db import IntegrityError

from backend.tunisovereign_core.models import (
    AgentLoopExecution,
    Clinic,
    Medication,
    MedicationStock,
    Patient,
    StakeholderUser,
    TransferOrder,
)

pytestmark = pytest.mark.django_db


def test_runway_days_uses_14_day_average():
    stock = MedicationStock(quantity_on_hand=40, avg_daily_dispensation_14d=10.0, daily_quota_limit=15)
    assert stock.runway_days == 4.0  # < 5 days -> CRITICAL per Table 2
    assert MedicationStock(quantity_on_hand=40, avg_daily_dispensation_14d=0, daily_quota_limit=1).runway_days is None


def test_cnam_id_is_hashed_not_stored():
    h = Patient.hash_cnam_id("CNAM-12345")
    assert len(h) == 64 and "12345" not in h


def test_transfer_to_same_clinic_is_rejected(monkeypatch):
    monkeypatch.setenv("DEMO_USER_PASSWORD", "test-only-pass")
    call_command("seed_medguard")
    clinic = Clinic.objects.first()
    execution = AgentLoopExecution.objects.create(
        thread_id="t-1", trigger_source="GRPC_ANOMALY", final_recommendation="", confidence_score=0.9
    )
    with pytest.raises(IntegrityError):
        TransferOrder.objects.create(
            agent_execution=execution, medication=Medication.objects.first(),
            from_clinic=clinic, to_clinic=clinic, quantity=10,
        )


def test_seed_is_idempotent_and_creates_one_user_per_role(monkeypatch):
    monkeypatch.setenv("DEMO_USER_PASSWORD", "test-only-pass")
    call_command("seed_medguard")
    call_command("seed_medguard")
    assert Clinic.objects.count() == 12
    assert MedicationStock.objects.count() == 12 * 8
    assert set(StakeholderUser.objects.values_list("role", flat=True)) == set(StakeholderUser.Role.values)
