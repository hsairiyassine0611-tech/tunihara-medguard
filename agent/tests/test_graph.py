"""Agent tests: no LLM (deterministic rules), MCP in memory, real PostgreSQL checkpointer (test DB)."""
import asyncio
from datetime import timedelta

import pytest
from asgiref.sync import sync_to_async
from django.core.management import call_command
from django.db import connections
from django.utils import timezone

from agent.graph import aget_checkpoint, resume_agent, run_agent
from backend.tunisovereign_core.models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    Clinic,
    Medication,
    MedicationStock,
    OnChainZKReceipt,
    Patient,
    Prescription,
    TransferOrder,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def setup_env(monkeypatch):
    monkeypatch.setenv("DEMO_USER_PASSWORD", "test-only-pass")
    monkeypatch.setenv("LLM_PROVIDER", "none")
    monkeypatch.delenv("MCP_SERVER_URL", raising=False)  # in-memory MCP
    monkeypatch.setattr("agent.graph._ledger", lambda: None)  # no real chain: the ledger has its own tests
    call_command("seed_medguard")
    yield
    asyncio.run(sync_to_async(connections.close_all)())


@pytest.fixture
def kasserine_insulin_shortage():
    """KAS-HR-01 has 2 days of insulin; its CNAM quota allows 70 units per transfer; GAF-HR-01 has surplus."""
    MedicationStock.objects.filter(clinic__code="KAS-HR-01", medication__code="INS-GLA").update(
        quantity_on_hand=20, avg_daily_dispensation_14d=10.0, daily_quota_limit=10)
    MedicationStock.objects.filter(clinic__code="GAF-HR-01", medication__code="INS-GLA").update(
        quantity_on_hand=5000, avg_daily_dispensation_14d=10.0)
    clinic, insulin = Clinic.objects.get(code="KAS-HR-01"), Medication.objects.get(code="INS-GLA")
    patient = Patient.objects.create(cnam_id_hash=Patient.hash_cnam_id("CNAM-TEST-1"), governorate="Kasserine",
                                     chronic_condition="DIABETES", registered_clinic=clinic)
    today = timezone.localdate()
    Prescription.objects.create(patient=patient, medication=insulin, prescriber_clinic=clinic, daily_dose_units=1,
                                issued_at=today - timedelta(days=5), valid_until=today + timedelta(days=60))
    return AnomalyAndForecastEvent.objects.create(clinic=clinic, medication=insulin, anomaly_type="STOCKOUT_RISK",
                                                  severity="CRITICAL", z_score=3.4, isolation_forest_score=-0.2,
                                                  stock_runway_days=2.0)


def test_anomaly_triggers_transfer_with_quota_self_correction(kasserine_insulin_shortage):
    execution = run_agent("GRPC_ANOMALY", anomaly_id=kasserine_insulin_shortage.id)

    order = TransferOrder.objects.get(agent_execution=execution)
    assert order.to_clinic.code == "KAS-HR-01" and order.from_clinic.code == "GAF-HR-01"
    assert order.quantity == 70  # 120 needed for 14 days, capped by the replan loop at the CNAM quota (7 x 10)
    assert order.status == "PROPOSED"  # the agent only proposes: the national admin decides
    trace = execution.parsed_intent_json
    assert trace["status"] == "AWAITING_APPROVAL"
    assert trace["zk_commitment"].startswith("0x") and len(trace["zk_commitment"]) == 66
    checks = [t for t in execution.mcp_tools_invoked if t["tool"] == "check_cnam_quota"]
    assert [c["result"]["within_quota"] for c in checks] == [False, True]  # refused once, accepted once
    assert all(t["args"] for t in execution.mcp_tools_invoked)  # dashboard columns are filled
    assert set(execution.skills_executed) == {"EpidemiologicalSurgeForecasterSkill",
                                              "DuplicatePrescriptionAnomalySkill",
                                              "ZKPatientEligibilityProverSkill"}
    assert "DIABETES" not in execution.final_recommendation  # no diagnosis in the output


def test_admin_approval_resumes_the_agent_which_anchors(kasserine_insulin_shortage, monkeypatch):
    calls = []

    def fake_anchor(order, commitment, public_inputs):
        calls.append((order.quantity, commitment, public_inputs))
        return OnChainZKReceipt.objects.create(agent_execution=order.agent_execution, zk_commitment_hash=commitment,
                                               public_inputs_json={}, tx_hash="0x" + "0" * 64, block_number=1,
                                               is_verified_on_chain=True)
    monkeypatch.setattr("agent.graph._ledger", lambda: fake_anchor)

    execution = run_agent("GRPC_ANOMALY", anomaly_id=kasserine_insulin_shortage.id)
    assert not calls  # nothing goes on-chain before the human decision

    execution = resume_agent(execution.thread_id, True, "admin_national")

    assert execution.parsed_intent_json["status"] == "ANCHORED"
    assert execution.parsed_intent_json["approved_by"] == "admin_national"
    assert TransferOrder.objects.get(agent_execution=execution).status == "ANCHORED"
    quantity, commitment, public_inputs = calls[0]
    assert quantity == 70 and commitment == execution.parsed_intent_json["zk_commitment"]
    assert public_inputs["max_quota"] == 70 and "DIABETES" not in str(public_inputs)
    with pytest.raises(LookupError):  # a decided transfer cannot be decided again
        resume_agent(execution.thread_id, True, "admin_national")


def test_admin_rejection_ends_without_anchoring(kasserine_insulin_shortage, monkeypatch):
    monkeypatch.setattr("agent.graph._ledger", lambda: pytest.fail("rejected transfers must not be anchored"))
    execution = run_agent("GRPC_ANOMALY", anomaly_id=kasserine_insulin_shortage.id)

    execution = resume_agent(execution.thread_id, False, "admin_national")

    assert execution.parsed_intent_json["status"] == "REJECTED"
    assert TransferOrder.objects.get(agent_execution=execution).status == "REJECTED"
    assert not OnChainZKReceipt.objects.exists()


def test_only_the_national_admin_can_approve_through_the_api(kasserine_insulin_shortage):
    from rest_framework.test import APIClient
    from backend.tunisovereign_core.models import StakeholderUser

    execution = run_agent("GRPC_ANOMALY", anomaly_id=kasserine_insulin_shortage.id)
    url = f"/api/v1/transfer-orders/{TransferOrder.objects.get(agent_execution=execution).id}/approve/"

    def post_as(username):
        client = APIClient()
        client.force_authenticate(StakeholderUser.objects.get(username=username))
        return client.post(url)
    assert post_as("auditeur_sfax").status_code == 403
    r = post_as("admin_national")
    assert r.status_code == 200 and r.json()["status"] == "APPROVED"  # no chain in tests: AWAITING_CHAIN
    assert AgentLoopExecution.objects.get(id=execution.id).parsed_intent_json["status"] == "AWAITING_CHAIN"


def test_state_is_checkpointed_in_postgres(kasserine_insulin_shortage):
    execution = run_agent("GRPC_ANOMALY", anomaly_id=kasserine_insulin_shortage.id)
    saved = asyncio.run(aget_checkpoint(execution.thread_id))
    assert saved["replans"] == 1 and saved["units"] == 70 and saved["transfer_order_id"]  # paused, waiting


def test_healthy_stock_and_low_anomaly_means_no_action():
    anomaly = AnomalyAndForecastEvent.objects.create(
        clinic=Clinic.objects.get(code="SFX-HR-01"), medication=Medication.objects.get(code="AML-5"),
        anomaly_type="EPIDEMIC_SURGE", severity="LOW", z_score=1.0, isolation_forest_score=0.1)
    execution = run_agent("GRPC_ANOMALY", anomaly_id=anomaly.id)
    assert execution.parsed_intent_json["status"] == "NO_ACTION"
    assert not TransferOrder.objects.exists()


def test_darja_intent_detects_the_medication_and_runs_the_agent(kasserine_insulin_shortage):
    from rest_framework.test import APIClient
    from backend.tunisovereign_core.models import StakeholderUser

    pharmacist = StakeholderUser.objects.create_user(username="pharma_kas", password="x", role="CLINIC_PHARMACIST",
                                                     governorate="Kasserine",
                                                     clinic=Clinic.objects.get(code="KAS-HR-01"))
    client = APIClient()
    client.force_authenticate(pharmacist)
    r = client.post("/api/v1/darja-intent/", {"text": "ya khouya ma3andich l'insuline, el stock bech youfa"},
                    format="json")
    assert r.status_code == 200, r.json()
    assert r.json()["status"] == "AWAITING_APPROVAL" and r.json()["transfer_order"]["quantity"] == 70
    assert AgentLoopExecution.objects.get(thread_id=r.json()["thread_id"]).trigger_source == "DARJA_INTENT"


def test_darja_without_known_medication_asks_for_it():
    from rest_framework.test import APIClient
    from backend.tunisovereign_core.models import StakeholderUser

    client = APIClient()
    client.force_authenticate(StakeholderUser.objects.get(username="pharmacien_tunis"))
    r = client.post("/api/v1/darja-intent/", {"text": "3aslema, chnouwa a7wel el stock ?"}, format="json")
    assert r.status_code == 200 and r.json()["status"] == "NEEDS_MEDICATION"


def test_run_agent_requires_exactly_one_source():
    with pytest.raises(ValueError):
        run_agent("GRPC_ANOMALY")
