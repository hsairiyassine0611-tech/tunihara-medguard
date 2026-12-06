"""Tests du temps réel (T02) : signaux -> publish_event, flux SSE /events/, audit Celery.

CE QUI EST VÉRIFIÉ (côté métier)
    - Chaque nouvelle alerte, décision d'agent ou preuve blockchain déclenche UNE notification.
    - Aucune notification pour une simple modification, ni pour une ligne annulée (rollback).
    - Une panne de Redis n'empêche jamais l'enregistrement d'une alerte.
    - Le flux /events/ respecte le format du contrat de l'équipe et envoie un « ping ».
    - L'audit horaire ne liste que les stocks à moins de 5 jours de rupture.

LIAISONS AVEC LES AUTRES FICHIERS
    - events.py / tasks.py : le code testé.
    - models.py            : on crée des alertes, exécutions d'agent et reçus de test.
    - seed_medguard.py     : remplit la base de test.
    - IN_MEMORY            : remplace Redis par une boîte aux lettres en mémoire pendant les tests.
"""
import json

import pytest
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from channels.testing import ApplicationCommunicator
from django.core.management import call_command

from backend.tunisovereign_core import events
from backend.tunisovereign_core.events import GROUP, EventStreamConsumer
from backend.tunisovereign_core.models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    Clinic,
    Medication,
    MedicationStock,
    OnChainZKReceipt,
)
from backend.tunisovereign_core.tasks import scheduled_stock_audit

# Boîte aux lettres en mémoire : les tests du flux n'ont pas besoin d'un vrai Redis.
IN_MEMORY = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


@pytest.fixture
def seeded(db, monkeypatch):
    monkeypatch.setenv("DEMO_USER_PASSWORD", "test-only-pass")
    call_command("seed_medguard")


@pytest.fixture
def published(monkeypatch):
    """Enregistre les appels à publish_event au lieu de les envoyer à Redis (pour les compter)."""
    calls = []
    monkeypatch.setattr(events, "publish_event", lambda t, i: calls.append({"type": t, "id": i}))
    return calls


def make_anomaly():
    """Simule ce que fera le détecteur ML de P3 : une alerte de rupture CRITICAL."""
    return AnomalyAndForecastEvent.objects.create(
        clinic=Clinic.objects.first(), medication=Medication.objects.first(),
        anomaly_type="STOCKOUT_RISK", severity="CRITICAL", z_score=3.5, isolation_forest_score=-0.3)


# --- Signaux (côté émetteur) ---------------------------------------------------------
def test_new_anomaly_agent_and_receipt_publish_one_event_each(seeded, published, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        anomaly = make_anomaly()
        execution = AgentLoopExecution.objects.create(
            thread_id="t-1", trigger_source="GRPC_ANOMALY", anomaly=anomaly,
            final_recommendation="ok", confidence_score=0.9)
        receipt = OnChainZKReceipt.objects.create(
            agent_execution=execution, zk_commitment_hash="0x" + "a" * 64,
            tx_hash="0x" + "b" * 64, block_number=7)
    assert published == [{"type": "anomaly", "id": anomaly.pk},
                         {"type": "agent", "id": execution.pk},
                         {"type": "receipt", "id": receipt.pk}]


def test_update_does_not_publish(seeded, published, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        anomaly = make_anomaly()
    published.clear()
    with django_capture_on_commit_callbacks(execute=True):
        anomaly.severity = "MEDIUM"
        anomaly.save()
    assert published == []


def test_no_event_if_transaction_rolls_back(seeded, published, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        make_anomaly()
    assert published == []  # envoyé seulement après le COMMIT, jamais pour une ligne non enregistrée
    # une seule action SSE en attente (le signal n8n de T09 ajoute la sienne, comptée à part)
    assert sum("_on_created" in c.__qualname__ for c in callbacks) == 1


def test_publish_never_breaks_the_save_when_redis_is_down(seeded, monkeypatch, django_capture_on_commit_callbacks):
    class BrokenLayer:
        async def group_send(self, *a, **k):
            raise ConnectionError("redis down")
    monkeypatch.setattr(events, "get_channel_layer", lambda: BrokenLayer())
    with django_capture_on_commit_callbacks(execute=True):
        anomaly = make_anomaly()
    assert AnomalyAndForecastEvent.objects.filter(pk=anomaly.pk).exists()


# --- Flux SSE (côté récepteur) -------------------------------------------------------
def test_sse_stream_receives_events_in_contract_format(settings):
    settings.CHANNEL_LAYERS = IN_MEMORY

    async def scenario():
        comm = ApplicationCommunicator(EventStreamConsumer.as_asgi(),
                                       {"type": "http", "method": "GET", "path": "/events/", "headers": []})
        await comm.send_input({"type": "http.request", "body": b""})
        start = await comm.receive_output(timeout=2)
        assert start["status"] == 200
        assert (b"Content-Type", b"text/event-stream") in start["headers"]
        assert (await comm.receive_output(timeout=2))["body"] == b": connected\n\n"

        await get_channel_layer().group_send(GROUP, {"type": "medguard.event", "event_type": "anomaly", "id": 42})
        chunk = (await comm.receive_output(timeout=2))["body"].decode()
        assert chunk.startswith("event: anomaly\n")
        assert json.loads(chunk.split("data: ")[1]) == {"type": "anomaly", "id": 42}
        await comm.send_input({"type": "http.disconnect"})
        await comm.wait(timeout=2)  # le flux se termine proprement quand le client part

    async_to_sync(scenario)()


def test_sse_sends_heartbeat_when_idle(settings, monkeypatch):
    settings.CHANNEL_LAYERS = IN_MEMORY
    monkeypatch.setattr(EventStreamConsumer, "HEARTBEAT_SECONDS", 0.1)

    async def scenario():
        comm = ApplicationCommunicator(EventStreamConsumer.as_asgi(),
                                       {"type": "http", "method": "GET", "path": "/events/", "headers": []})
        await comm.send_input({"type": "http.request", "body": b""})
        await comm.receive_output(timeout=2)  # headers
        await comm.receive_output(timeout=2)  # ": connected"
        assert (await comm.receive_output(timeout=2))["body"] == b": ping\n\n"
        await comm.send_input({"type": "http.disconnect"})
        await comm.wait(timeout=2)

    async_to_sync(scenario)()


# --- Tâche Celery (audit horaire) ----------------------------------------------------
def test_scheduled_audit_lists_only_stocks_under_5_days(seeded):
    MedicationStock.objects.update(quantity_on_hand=1000, avg_daily_dispensation_14d=10.0)  # 100 jours
    stock = MedicationStock.objects.select_related("clinic", "medication").first()
    stock.quantity_on_hand = 20  # 2 jours restants -> critique
    stock.save()
    assert scheduled_stock_audit() == [
        {"clinic": stock.clinic.code, "medication": stock.medication.code, "runway_days": 2.0}]
