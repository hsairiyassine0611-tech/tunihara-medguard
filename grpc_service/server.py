"""Serveur gRPC d'ingestion Tunihara-MedGuard (T12).

Lancement :  python -m grpc_service.server        (port GRPC_PORT, défaut 50051)
Remplace l'ancien serveur agricole TuniSovereign (TelemetryIngestService).
"""
import logging
import os
from collections import Counter
from concurrent import futures

import grpc

from . import hmac_utils, ingest
from . import tunihara_pb2 as pb2
from . import tunihara_pb2_grpc as pb2_grpc

log = logging.getLogger("grpc_service")


def _no_hook(accepted_count: int):
    """Point d'accroche pour T14/T16 : après un lot, lancer ML/agent.
    Doit retourner (anomaly_triggered: bool, agent_thread_id: str)."""
    return False, ""


class MedGuardService(pb2_grpc.MedGuardServiceServicer):
    """`on_batch_done(accepted_count)` : accroche d'origine (T12), toujours acceptée.
    `on_batch_events(keys)` : accroche T14/T16, reçoit l'ensemble des (clinic_code, medication_code,
    jour UTC) acceptés dans le flux ; si elle est fournie, elle remplace `on_batch_done`.
    Les deux retournent (anomaly_triggered: bool, agent_thread_id: str)."""

    def __init__(self, repo, secret: bytes, on_batch_done=_no_hook, close_connections=None,
                 on_batch_events=None):
        self.repo = repo
        self.secret = secret
        self.on_batch_done = on_batch_done
        self.on_batch_events = on_batch_events
        self._close = close_connections or (lambda: None)

    def StreamDispensation(self, request_iterator, context):
        accepted = rejected = 0
        reasons = Counter()
        keys = set()
        try:
            for packet in request_iterator:
                result = ingest.process_packet(packet, self.repo, self.secret)
                if result.accepted:
                    accepted += 1
                    keys.add(ingest.packet_key(packet))
                else:
                    rejected += 1
                    reasons[result.reason] += 1
                    log.warning("paquet rejeté (%s) clinique=%s", result.reason, packet.clinic_code)
        finally:
            self._close()
        anomaly, thread_id = (False, "")
        if accepted and self.on_batch_events is not None:
            anomaly, thread_id = self.on_batch_events(keys)
        elif accepted:
            anomaly, thread_id = self.on_batch_done(accepted)
        message = ", ".join(f"{r}={n}" for r, n in sorted(reasons.items())) or "ok"
        return pb2.IngestAck(accepted_count=accepted, rejected_count=rejected, message=message,
                             agent_thread_id=thread_id or "", anomaly_triggered=bool(anomaly))

    def EvaluateClinicShortage(self, request, context):
        try:
            stock, avg = self.repo.get_stock_snapshot(request.clinic_code, request.medication_code)
        except LookupError:
            context.abort(grpc.StatusCode.NOT_FOUND, "clinique, médicament ou stock inconnu")
        finally:
            self._close()
        runway, severity = ingest.classify_runway(stock, avg)
        message = "" if avg and avg > 0 else "moyenne 14 j absente"
        return pb2.ClinicShortageResponse(severity=severity, stock_runway_days=runway,
                                          message=message, current_stock=stock)


def build_server(repo, secret: bytes, address="[::]:50051", max_workers=10, **kwargs):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=max_workers))
    pb2_grpc.add_MedGuardServiceServicer_to_server(MedGuardService(repo, secret, **kwargs), server)
    port = server.add_insecure_port(address)
    return server, port


def main():
    logging.basicConfig(level=logging.INFO)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django
    django.setup()
    from django.db import close_old_connections

    from backend.tunisovereign_core.ml_anomaly import grpc_batch_hook
    from .repository import DjangoRepository

    address = f"[::]:{os.environ.get('GRPC_PORT', '50051')}"
    # T14 : à la fin de chaque flux, le détecteur ML évalue les couples (clinique, médicament, jour) reçus.
    server, port = build_server(DjangoRepository(), hmac_utils.get_secret(), address=address,
                                close_connections=close_old_connections, on_batch_events=grpc_batch_hook)
    server.start()
    log.info("gRPC Tunihara-MedGuard à l'écoute sur le port %s", port)
    server.wait_for_termination()


if __name__ == "__main__":
    main()
