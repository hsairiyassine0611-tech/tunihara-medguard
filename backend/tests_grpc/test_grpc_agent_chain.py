"""T16 — Chaîne gRPC -> ML -> agent : une anomalie CRITICAL lance l'agent et son thread revient dans IngestAck.

Trois niveaux :
1. règles du pont (quel agent, combien de fois, que se passe-t-il si l'agent échoue) — agent simulé ;
2. vrai serveur gRPC + vrai détecteur + agent simulé (rapide, ne dépend pas de la branche de P4) ;
3. vrai serveur gRPC + vrai détecteur + **vrai agent LangGraph de P4** (sauté si `agent/graph.py` est absent).
"""
from datetime import date, datetime, time, timedelta, timezone

import pytest
from test_grpc_ml_chain import SECRET, chain, rows  # noqa: F401  (chain est une fixture)

from backend.tunisovereign_core.models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    Clinic,
    Medication,
)
from grpc_service import agent_bridge

pytestmark = pytest.mark.django_db(transaction=True)


class FakeAgent:
    """Respecte le contrat run_agent(trigger, anomaly_id=...) -> AgentLoopExecution."""

    def __init__(self, fail_after_create=False, fail_before_create=False):
        self.calls = []
        self.fail_after_create, self.fail_before_create = fail_after_create, fail_before_create

    def __call__(self, trigger, anomaly_id=None, execution_id=None):
        self.calls.append((trigger, anomaly_id))
        if self.fail_before_create:
            raise RuntimeError("MCP injoignable")
        execution = AgentLoopExecution.objects.create(
            thread_id=f"anomaly-{anomaly_id}-fake", trigger_source=trigger, anomaly_id=anomaly_id,
            final_recommendation="", confidence_score=0.0)
        if self.fail_after_create:
            raise RuntimeError("LLM en panne")
        return execution


@pytest.fixture
def fake_agent(monkeypatch):
    monkeypatch.delenv("MEDGUARD_AGENT_TRIGGER", raising=False)
    agent = FakeAgent()
    monkeypatch.setattr(agent_bridge, "load_run_agent", lambda: agent)
    return agent


def make_anomaly(code, anomaly_type, runway=None, z=3.5):
    clinic, _ = Clinic.objects.get_or_create(code=code, defaults={
        "name": code, "governorate": "Kasserine", "clinic_type": "REGIONAL_HOSPITAL"})
    med, _ = Medication.objects.get_or_create(code="INS-GLA", defaults={
        "dci_name": "Insuline", "therapeutic_class": "DIABETES"})
    return AnomalyAndForecastEvent.objects.create(
        clinic=clinic, medication=med, anomaly_type=anomaly_type, severity="CRITICAL",
        z_score=z, isolation_forest_score=0.1, stock_runway_days=runway)


# --- 1. Règles du pont -------------------------------------------------------------------------------

def test_one_agent_for_the_most_urgent_anomaly(fake_agent):
    hoarding = make_anomaly("KAS-HR-01", "HOARDING", runway=20, z=6)
    stockout = make_anomaly("KAS-HR-02", "STOCKOUT_RISK", runway=2)
    assert agent_bridge.on_critical_anomalies([hoarding, stockout]) == f"anomaly-{stockout.pk}-fake"
    assert fake_agent.calls == [("GRPC_ANOMALY", stockout.pk)]


def test_never_two_agents_for_the_same_anomaly(fake_agent):
    anomaly = make_anomaly("KAS-HR-01", "HOARDING")
    first = agent_bridge.on_critical_anomalies([anomaly])
    assert agent_bridge.on_critical_anomalies([anomaly]) == first
    assert len(fake_agent.calls) == 1 and AgentLoopExecution.objects.count() == 1


def test_nothing_to_do_without_critical_or_when_disabled(fake_agent, monkeypatch):
    assert agent_bridge.on_critical_anomalies([]) == ""
    monkeypatch.setenv("MEDGUARD_AGENT_TRIGGER", "0")
    assert agent_bridge.on_critical_anomalies([make_anomaly("KAS-HR-01", "HOARDING")]) == ""
    assert fake_agent.calls == []


def test_missing_agent_module_gives_empty_thread(monkeypatch):
    monkeypatch.setattr(agent_bridge, "load_run_agent", lambda: None)
    assert agent_bridge.on_critical_anomalies([make_anomaly("KAS-HR-01", "HOARDING")]) == ""


def test_agent_failure_never_raises_and_keeps_its_trace(monkeypatch):
    anomaly = make_anomaly("KAS-HR-01", "HOARDING")
    monkeypatch.setattr(agent_bridge, "load_run_agent", lambda: FakeAgent(fail_before_create=True))
    assert agent_bridge.on_critical_anomalies([anomaly]) == ""
    monkeypatch.setattr(agent_bridge, "load_run_agent", lambda: FakeAgent(fail_after_create=True))
    assert agent_bridge.on_critical_anomalies([anomaly]) == f"anomaly-{anomaly.pk}-fake"


# --- 2. Vrai gRPC + vrai détecteur, agent simulé -----------------------------------------------------

def test_injected_spike_returns_agent_thread_in_ingest_ack(chain, fake_agent):  # noqa: F811
    from simulator.realistic_simulator import rows_to_packets

    ack = chain.StreamDispensation(rows_to_packets(rows([18, 22] * 7), SECRET))
    assert (ack.anomaly_triggered, ack.agent_thread_id) == (False, "")
    assert fake_agent.calls == []

    ack = chain.StreamDispensation(rows_to_packets(rows([40], start=date(2026, 11, 15)), SECRET))
    anomaly = AnomalyAndForecastEvent.objects.get()
    assert ack.anomaly_triggered is True
    assert ack.agent_thread_id == f"anomaly-{anomaly.pk}-fake"
    execution = AgentLoopExecution.objects.get(thread_id=ack.agent_thread_id)
    assert (execution.trigger_source, execution.anomaly_id) == ("GRPC_ANOMALY", anomaly.pk)

    # Nouvelle dispensation le même jour : même anomalie, l'agent n'est pas relancé.
    ack = chain.StreamDispensation(rows_to_packets(rows([5], start=date(2026, 11, 15)), SECRET))
    assert ack.agent_thread_id == execution.thread_id
    assert len(fake_agent.calls) == 1


# --- 3. Vrai gRPC + vrai détecteur + vrai agent LangGraph (T19, P4) ----------------------------------

def test_injected_spike_runs_real_langgraph_agent(monkeypatch):
    pytest.importorskip("agent.graph", reason="agent T19 (P4) absent de cette branche")
    import asyncio

    import grpc
    from asgiref.sync import sync_to_async
    from django.core.management import call_command
    from django.db import close_old_connections, connections

    from backend.tunisovereign_core import ml_anomaly
    from backend.tunisovereign_core.models import MedicationStock
    from grpc_service import tunihara_pb2_grpc as pb2_grpc
    from grpc_service.repository import DjangoRepository
    from grpc_service.server import build_server
    from simulator.realistic_simulator import rows_to_packets

    monkeypatch.delenv("MEDGUARD_AGENT_TRIGGER", raising=False)
    monkeypatch.setenv("DEMO_USER_PASSWORD", "test-only-pass")
    monkeypatch.setenv("LLM_PROVIDER", "none")            # règles déterministes de l'agent, sans réseau
    monkeypatch.delenv("MCP_SERVER_URL", raising=False)   # serveur MCP en mémoire
    call_command("seed_medguard")
    MedicationStock.objects.filter(clinic__code="KAS-HR-01", medication__code="INS-GLA").update(
        quantity_on_hand=10_000, daily_quota_limit=10)
    MedicationStock.objects.filter(clinic__code="GAF-HR-01", medication__code="INS-GLA").update(
        quantity_on_hand=5000, avg_daily_dispensation_14d=10.0)
    ml_anomaly.reset_isolation_forest_cache()

    today = datetime.now(timezone.utc).date()
    def day_rows(units, first):
        return [{"clinic_code": "KAS-HR-01", "medication_code": "INS-GLA", "units_dispensed": u,
                 "iso_timestamp": datetime.combine(first + timedelta(days=i), time(1), timezone.utc).isoformat()}
                for i, u in enumerate(units)]

    server, port = build_server(DjangoRepository(), SECRET, address="localhost:0",
                                close_connections=close_old_connections,
                                on_batch_events=ml_anomaly.grpc_batch_hook)
    server.start()
    channel = grpc.insecure_channel(f"localhost:{port}")
    try:
        stub = pb2_grpc.MedGuardServiceStub(channel)
        stub.StreamDispensation(rows_to_packets(day_rows([18, 22] * 7, today - timedelta(days=14)), SECRET))
        ack = stub.StreamDispensation(rows_to_packets(day_rows([90], today), SECRET))
    finally:
        channel.close()
        server.stop(0)
        asyncio.run(sync_to_async(connections.close_all)())

    assert ack.anomaly_triggered is True
    assert ack.agent_thread_id != ""
    execution = AgentLoopExecution.objects.get(thread_id=ack.agent_thread_id)
    assert execution.trigger_source == "GRPC_ANOMALY"
    assert execution.anomaly.severity == "CRITICAL"
    assert execution.anomaly.clinic.code == "KAS-HR-01"
    assert execution.final_recommendation != ""            # l'agent est allé jusqu'au bout (nœud finalize)
