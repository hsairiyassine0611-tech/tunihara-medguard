"""T16 — Pont entre les anomalies CRITICAL du détecteur (T14) et l'agent LangGraph (T19, P4).

Chaîne complète :
    simulateur --gRPC--> server.StreamDispensation --(clés reçues)--> ml_anomaly.grpc_batch_hook
        --> evaluate_keys (T14) --> anomalies CRITICAL --> on_critical_anomalies (ICI)
        --> agent.graph.run_agent("GRPC_ANOMALY", anomaly_id=...) --> IngestAck.agent_thread_id

Contrat de P4 (docs/PLAN.md § 3) :
    agent/graph.py : run_agent(trigger: str, anomaly_id: int | None = None,
                               execution_id: int | None = None) -> AgentLoopExecution

Règles :
- un flux gRPC lance **au plus un** agent : celui de l'anomalie CRITICAL la plus urgente ;
- jamais deux agents pour la même anomalie (un flux rejoué renvoie le thread_id existant) ;
- l'agent ne fait **jamais** échouer l'ingestion : les dispensations sont déjà en base. Si l'agent plante
  après avoir créé son exécution, on renvoie quand même son thread_id (la trace est consultable) ;
- tant que `agent/graph.py` n'est pas présent (branche de P4 non fusionnée), on renvoie "" ;
- `MEDGUARD_AGENT_TRIGGER=0` coupe le lancement de l'agent (rejeu d'un long historique, tests de charge).
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger("medguard.agent_bridge")

AGENT_TRIGGER = "GRPC_ANOMALY"   # AgentLoopExecution.TriggerSource.GRPC_ANOMALY

# Ordre de priorité quand un flux produit plusieurs anomalies CRITICAL : on confie à l'agent
# celle qui menace le plus vite les patients.
TYPE_PRIORITY = {"STOCKOUT_RISK": 0, "EPIDEMIC_SURGE": 1, "HOARDING": 2, "DUPLICATE_PRESCRIPTION": 3}


def pick_anomaly_for_agent(critical_anomalies):
    """La plus urgente : rupture d'abord, puis runway le plus court, puis z-score le plus fort."""
    def urgency(a):
        runway = a.stock_runway_days if a.stock_runway_days is not None else float("inf")
        return (TYPE_PRIORITY.get(a.anomaly_type, 9), runway, -a.z_score)
    return min(critical_anomalies, key=urgency) if critical_anomalies else None


def agent_enabled() -> bool:
    return os.environ.get("MEDGUARD_AGENT_TRIGGER", "1") != "0"


def load_run_agent():
    """`agent.graph.run_agent` (T19), ou None si l'agent de P4 n'est pas disponible."""
    try:
        from agent.graph import run_agent
    except ImportError as exc:
        log.info("agent T19 indisponible (%s) : anomalie enregistrée sans lancer l'agent", exc)
        return None
    return run_agent


def _latest_thread_id(anomaly) -> str:
    from backend.tunisovereign_core.models import AgentLoopExecution

    execution = (AgentLoopExecution.objects.filter(anomaly_id=anomaly.pk)
                 .order_by("-created_at", "-pk").first())
    return execution.thread_id if execution else ""


def on_critical_anomalies(critical_anomalies) -> str:
    """Lance l'agent sur l'anomalie CRITICAL la plus urgente ; retourne son thread_id, ou "".

    Ne lève jamais d'exception.
    """
    if not critical_anomalies or not agent_enabled():
        return ""
    target = pick_anomaly_for_agent(critical_anomalies)
    try:
        existing = _latest_thread_id(target)
        if existing:   # pas deux agents pour la même anomalie
            return existing
        run_agent = load_run_agent()
        if run_agent is None:
            return ""
        execution = run_agent(AGENT_TRIGGER, anomaly_id=target.pk)
        log.warning("agent lancé sur %s#%s : thread %s", target.anomaly_type, target.pk, execution.thread_id)
        return execution.thread_id
    except Exception:   # noqa: BLE001 — l'ingestion est déjà en base, on ne la remet pas en cause
        log.exception("échec de l'agent sur l'anomalie #%s", getattr(target, "pk", "?"))
        try:
            return _latest_thread_id(target)   # l'agent a pu créer son exécution avant d'échouer
        except Exception:   # noqa: BLE001
            return ""
