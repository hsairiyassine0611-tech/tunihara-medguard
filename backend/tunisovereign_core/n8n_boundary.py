"""Boundary choreography between Django 6 and self-hosted n8n (T09).

Architectural rule (Spec section 2.3):
- Internal core (gRPC telemetry, ML detection, LangGraph loop, MCP tools, Web3 signing) stays in Python.
- n8n handles ONLY system boundary triggers:
  1. Inbound scheduled CNAM critical-stock audit: POST /api/v1/n8n/inbound/ authenticated via N8N_INBOUND_TOKEN.
  2. Outbound escalation webhook on CRITICAL AnomalyAndForecastEvent or verified OnChainZKReceipt.
- Zero patient identity, CNAM number, diagnosis, medication name/code, or cryptographic salt is ever emitted.
"""
import hmac
import logging
import os
import uuid

import requests
from django.db import transaction
from django.db.models import F
from django.db.models.signals import post_save
from rest_framework import permissions, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from .models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    MedicationStock,
    OnChainZKReceipt,
)

logger = logging.getLogger(__name__)

CRITICAL_RUNWAY_DAYS = 5
WEBHOOK_TIMEOUT_SECONDS = 3


def dispatch_outbound_webhook(payload: dict) -> None:
    """Fire outbound JSON webhook to n8n; never raise or block database commits if n8n is offline."""
    webhook_url = os.environ.get("N8N_OUTBOUND_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return
    try:
        requests.post(webhook_url, json=payload, timeout=WEBHOOK_TIMEOUT_SECONDS)
    except Exception:
        logger.warning("n8n outbound webhook delivery failed for %s", payload.get("event_type"), exc_info=True)


def _on_anomaly_saved(sender, instance: AnomalyAndForecastEvent, created: bool, **kwargs) -> None:
    if not created or instance.severity != AnomalyAndForecastEvent.Severity.CRITICAL:
        return
    payload = {
        "event_type": "critical_anomaly",
        "anomaly_id": instance.id,
        "severity": instance.severity,
        "anomaly_type": instance.anomaly_type,
        "clinic_code": instance.clinic.code,
        "governorate": instance.clinic.governorate,
        "z_score": round(float(instance.z_score), 2),
        "stock_runway_days": instance.stock_runway_days,
        "forecasted_deficit_24h": instance.forecasted_deficit_24h,
        "detected_at": instance.detected_at.isoformat() if instance.detected_at else None,
    }
    transaction.on_commit(lambda: dispatch_outbound_webhook(payload))


def _on_receipt_saved(sender, instance: OnChainZKReceipt, created: bool, **kwargs) -> None:
    if not created or not instance.is_verified_on_chain:
        return
    pub = instance.public_inputs_json or {}
    payload = {
        "event_type": "zk_receipt",
        "receipt_id": instance.id,
        "agent_thread_id": instance.agent_execution.thread_id,
        "zk_commitment_hash": instance.zk_commitment_hash,
        "tx_hash": instance.tx_hash,
        "block_number": instance.block_number,
        "network_name": instance.network_name,
        "governorate": pub.get("governorate", ""),
        "quantity": pub.get("quantity"),
        "max_quota": pub.get("max_quota"),
    }
    transaction.on_commit(lambda: dispatch_outbound_webhook(payload))


def connect_n8n_signals() -> None:
    post_save.connect(
        _on_anomaly_saved,
        sender=AnomalyAndForecastEvent,
        dispatch_uid="n8n-AnomalyAndForecastEvent",
    )
    post_save.connect(
        _on_receipt_saved,
        sender=OnChainZKReceipt,
        dispatch_uid="n8n-OnChainZKReceipt",
    )


def _extract_inbound_token(request) -> str:
    header_token = request.headers.get("X-N8N-Token", "").strip()
    if header_token:
        return header_token
    auth = request.headers.get("Authorization", "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
def n8n_inbound_audit(request):
    """POST /api/v1/n8n/inbound/ — internal scheduled CNAM critical-stock audit triggered by n8n Cron."""
    expected_token = os.environ.get("N8N_INBOUND_TOKEN", "").strip()
    if not expected_token:
        return Response(
            {"detail": "N8N_INBOUND_TOKEN is not configured on the server."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    provided_token = _extract_inbound_token(request)
    if not provided_token:
        return Response(
            {"detail": "Missing X-N8N-Token header."},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    if not hmac.compare_digest(provided_token, expected_token):
        return Response(
            {"detail": "Invalid N8N_INBOUND_TOKEN."},
            status=status.HTTP_403_FORBIDDEN,
        )

    critical_qs = (
        MedicationStock.objects.select_related("clinic")
        .filter(
            avg_daily_dispensation_14d__gt=0,
            quantity_on_hand__lt=CRITICAL_RUNWAY_DAYS * F("avg_daily_dispensation_14d"),
        )
        .order_by("clinic__code", "id")
    )
    critical_stocks = [
        {
            "stock_id": s.id,
            "clinic_code": s.clinic.code,
            "governorate": s.clinic.governorate,
            "runway_days": s.runway_days,
        }
        for s in critical_qs
    ]

    thread_id = f"n8n-audit-{uuid.uuid4().hex[:10]}"
    execution = AgentLoopExecution.objects.create(
        thread_id=thread_id,
        trigger_source=AgentLoopExecution.TriggerSource.SCHEDULED_AUDIT,
        parsed_intent_json={
            "source": (request.data or {}).get("source", "n8n-cron"),
            "critical_stocks_count": len(critical_stocks),
        },
        final_recommendation=(
            f"Scheduled CNAM stock audit completed: {len(critical_stocks)} stock line(s) below "
            f"{CRITICAL_RUNWAY_DAYS}-day runway threshold."
        ),
        confidence_score=1.0,
    )
    logger.info(
        "n8n inbound scheduled CNAM audit (thread=%s): %d critical stock(s) detected",
        thread_id,
        len(critical_stocks),
    )

    return Response(
        {
            "status": "ok",
            "trigger": AgentLoopExecution.TriggerSource.SCHEDULED_AUDIT,
            "thread_id": execution.thread_id,
            "critical_stocks_count": len(critical_stocks),
            "critical_stocks": critical_stocks,
        },
        status=status.HTTP_200_OK,
    )
