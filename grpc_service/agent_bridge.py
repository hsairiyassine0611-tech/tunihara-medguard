"""T16 — Pont entre les anomalies CRITICAL et l'agent LangGraph (T19, P4).

ÉTAT : interface prête, intégration NON commencée (elle attend T19).
Aujourd'hui `on_critical_anomalies` ne lance aucun agent et renvoie "" : IngestAck.agent_thread_id
reste vide, IngestAck.anomaly_triggered est déjà renseigné par le détecteur T14.

Chaîne déjà en place :
    simulateur --gRPC--> server.StreamDispensation --(clés reçues)--> ml_anomaly.grpc_batch_hook
        --> evaluate_keys (T14) --> anomalies CRITICAL --> on_critical_anomalies (ICI) --> IngestAck

Contrat attendu de P4 (docs/PLAN.md § 3) :
    agent/graph.py : run_agent(trigger: str, anomaly_id: int | None = None,
                               execution_id: int | None = None) -> AgentLoopExecution

Pour brancher T16 quand T19 sera livré, remplacer le corps de `on_critical_anomalies` par :

    if not critical_anomalies or os.environ.get("MEDGUARD_AGENT_TRIGGER", "1") != "1":
        return ""
    from agent.graph import run_agent
    target = pick_anomaly_for_agent(critical_anomalies)
    if AgentLoopExecution.objects.filter(anomaly=target).exists():   # pas deux agents pour la même anomalie
        return AgentLoopExecution.objects.filter(anomaly=target).latest("created_at").thread_id
    return run_agent("GRPC_ANOMALY", anomaly_id=target.pk).thread_id

puis ajouter le test : un pic injecté -> IngestAck.agent_thread_id non vide, et l'exécution visible dans
/api/v1/agent-executions/.
"""
from __future__ import annotations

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


def on_critical_anomalies(critical_anomalies) -> str:
    """Retourne le thread_id de l'agent lancé, ou "" (T16 pas encore branché : voir l'en-tête)."""
    return ""
