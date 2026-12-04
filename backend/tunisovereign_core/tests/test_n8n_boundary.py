"""Tests for T09: Django <-> n8n inbound scheduled CNAM audit, outbound alerts, and workflow JSONs."""
import json
import logging
from pathlib import Path

import pytest
import requests
from django.core.management import call_command
from rest_framework.test import APIClient

from backend.tunisovereign_core import n8n_boundary
from backend.tunisovereign_core.models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    Clinic,
    Medication,
    MedicationStock,
    OnChainZKReceipt,
)

pytestmark = pytest.mark.django_db

ROOT_DIR = Path(__file__).resolve().parents[3]
INBOUND_URL = "/api/v1/n8n/inbound/"
TEST_TOKEN = "n8n-secret-inbound-token-2026"


@pytest.fixture
def seeded(monkeypatch):
    monkeypatch.setenv("DEMO_USER_PASSWORD", "test-only-pass")
    monkeypatch.setenv("N8N_INBOUND_TOKEN", TEST_TOKEN)
    call_command("seed_medguard")


def test_inbound_rejects_missing_or_invalid_token_and_handles_unconfigured(seeded, monkeypatch):
    client = APIClient()
    assert client.post(INBOUND_URL, {"trigger": "SCHEDULED_AUDIT"}, format="json").status_code == 401
    assert (
        client.post(
            INBOUND_URL,
            {"trigger": "SCHEDULED_AUDIT"},
            format="json",
            HTTP_X_N8N_TOKEN="wrong-token",
        ).status_code
        == 403
    )

    monkeypatch.delenv("N8N_INBOUND_TOKEN", raising=False)
    assert (
        client.post(
            INBOUND_URL,
            {"trigger": "SCHEDULED_AUDIT"},
            format="json",
            HTTP_X_N8N_TOKEN=TEST_TOKEN,
        ).status_code
        == 503
    )


def test_inbound_scheduled_audit_logs_and_reports_critical_stocks_without_medical_leakage(
    seeded, caplog
):
    MedicationStock.objects.update(quantity_on_hand=1000, avg_daily_dispensation_14d=10.0)
    crit_stock = MedicationStock.objects.select_related("clinic", "medication").get(
        clinic__code="KAS-HR-01", medication__code="INS-GLA"
    )
    crit_stock.quantity_on_hand = 25  # 2.5 days < 5 days -> CRITICAL
    crit_stock.save()

    client = APIClient()
    with caplog.at_level(logging.INFO):
        resp = client.post(
            INBOUND_URL,
            {"trigger": "SCHEDULED_AUDIT", "source": "n8n-boundary-cron"},
            format="json",
            HTTP_X_N8N_TOKEN=TEST_TOKEN,
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["critical_stocks_count"] == 1
    assert body["critical_stocks"][0]["clinic_code"] == "KAS-HR-01"
    assert body["critical_stocks"][0]["runway_days"] == 2.5
    assert any("n8n inbound scheduled CNAM audit" in rec.message for rec in caplog.records)

    run = AgentLoopExecution.objects.get(thread_id=body["thread_id"])
    assert run.trigger_source == AgentLoopExecution.TriggerSource.SCHEDULED_AUDIT
    for forbidden in ("INS-GLA", "Insuline", "DIABETES", "CNAM-DEMO"):
        assert forbidden.lower() not in json.dumps(body).lower()


def test_outbound_webhook_fires_only_on_critical_anomaly_and_verified_receipt(
    seeded, monkeypatch, django_capture_on_commit_callbacks
):
    sent = []
    monkeypatch.setenv("N8N_OUTBOUND_WEBHOOK_URL", "http://n8n-boundary:5678/webhook/medguard-outbound")
    monkeypatch.setattr(
        n8n_boundary.requests,
        "post",
        lambda url, json, timeout: sent.append((url, json, timeout)),
    )

    clinic = Clinic.objects.get(code="KAS-HR-01")
    med = Medication.objects.get(code="INS-GLA")

    with django_capture_on_commit_callbacks(execute=True):
        # MEDIUM anomaly must NOT trigger outbound escalation
        AnomalyAndForecastEvent.objects.create(
            clinic=clinic,
            medication=med,
            anomaly_type="EPIDEMIC_SURGE",
            severity="MEDIUM",
            z_score=2.2,
            isolation_forest_score=-0.1,
        )
        assert sent == []

        # CRITICAL anomaly MUST trigger outbound escalation without medical details
        crit = AnomalyAndForecastEvent.objects.create(
            clinic=clinic,
            medication=med,
            anomaly_type="STOCKOUT_RISK",
            severity="CRITICAL",
            z_score=3.6,
            isolation_forest_score=-0.35,
            stock_runway_days=2.0,
        )
        execution = AgentLoopExecution.objects.create(
            thread_id="thread-n8n-01",
            trigger_source="GRPC_ANOMALY",
            anomaly=crit,
            final_recommendation="Transfer approved",
            confidence_score=0.95,
        )
        OnChainZKReceipt.objects.create(
            agent_execution=execution,
            zk_commitment_hash="0x" + "1" * 64,
            public_inputs_json={"governorate": "Kasserine", "quantity": 40, "max_quota": 70},
            tx_hash="0x" + "2" * 64,
            block_number=42,
            is_verified_on_chain=True,
        )

    assert len(sent) == 2
    assert sent[0][1]["event_type"] == "critical_anomaly"
    assert sent[0][1]["clinic_code"] == "KAS-HR-01"
    assert sent[1][1]["event_type"] == "zk_receipt"
    assert sent[1][1]["tx_hash"] == "0x" + "2" * 64
    for _, payload, _ in sent:
        dump = json.dumps(payload).lower()
        for forbidden in ("ins-gla", "insuline", "diabetes", "salt", "cnam_id"):
            assert forbidden not in dump


def test_outbound_webhook_failure_never_breaks_database_writes(
    seeded, monkeypatch, django_capture_on_commit_callbacks
):
    monkeypatch.setenv("N8N_OUTBOUND_WEBHOOK_URL", "http://unreachable-n8n:5678/webhook/test")

    def broken_post(*args, **kwargs):
        raise requests.ConnectionError("n8n unreachable")

    monkeypatch.setattr(n8n_boundary.requests, "post", broken_post)

    with django_capture_on_commit_callbacks(execute=True):
        crit = AnomalyAndForecastEvent.objects.create(
            clinic=Clinic.objects.first(),
            medication=Medication.objects.first(),
            anomaly_type="STOCKOUT_RISK",
            severity="CRITICAL",
            z_score=4.0,
            isolation_forest_score=-0.4,
        )
    assert AnomalyAndForecastEvent.objects.filter(pk=crit.pk).exists()


def test_medguard_n8n_workflow_json_files_are_valid_connected_and_internal():
    outbound_path = ROOT_DIR / "workflows" / "medguard_outbound_alerts.json"
    inbound_path = ROOT_DIR / "workflows" / "medguard_inbound_scheduled_audit.json"
    assert outbound_path.exists() and inbound_path.exists()

    for path in (outbound_path, inbound_path):
        wf = json.loads(path.read_text(encoding="utf-8"))
        node_names = {n["name"] for n in wf["nodes"]}
        assert len(node_names) >= 2
        assert wf["connections"], f"{path.name} has empty connections"
        for src, targets in wf["connections"].items():
            assert src in node_names
            for branches in targets.get("main", []):
                for edge in branches:
                    assert edge["node"] in node_names
        assert "open-meteo" not in path.read_text(encoding="utf-8").lower()

    outbound_raw = outbound_path.read_text(encoding="utf-8")
    assert "TELEGRAM_ENABLED" in outbound_raw
    inbound_raw = inbound_path.read_text(encoding="utf-8")
    assert "N8N_INBOUND_TOKEN" in inbound_raw
    assert "/api/v1/n8n/inbound/" in inbound_raw
