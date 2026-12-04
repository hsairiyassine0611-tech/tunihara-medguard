"""T14/T16 : l'accroche `on_batch_events` reçoit les (clinique, médicament, jour UTC) acceptés. Sans base."""
from datetime import date

import grpc

from grpc_service import agent_bridge, ingest

from test_grpc_ingest import SECRET, FakeRepo, make_packet  # même dossier (pytest l'ajoute au sys.path)


def test_hook_receives_accepted_keys_only():
    from grpc_service import tunihara_pb2 as pb2, tunihara_pb2_grpc as pb2_grpc
    from grpc_service.server import build_server

    received = []

    def hook(keys):
        received.append(set(keys))
        return True, ""

    server, port = build_server(FakeRepo(), SECRET, address="localhost:0", on_batch_events=hook)
    server.start()
    try:
        with grpc.insecure_channel(f"localhost:{port}") as channel:
            packets = [
                make_packet(pb2, ts="2026-11-29T23:30:00+00:00"),
                make_packet(pb2, ts="2026-11-30T00:30:00+01:00"),           # = 29/11 23:30 UTC
                make_packet(pb2, clinic="SFX02", ts="2026-11-30T10:00:00+00:00"),
                make_packet(pb2, ts="2026-11-30T10:00:00+00:00", sig="0" * 64),   # rejeté
            ]
            ack = pb2_grpc.MedGuardServiceStub(channel).StreamDispensation(iter(packets))
    finally:
        server.stop(0)
    assert (ack.accepted_count, ack.rejected_count, ack.anomaly_triggered) == (3, 1, True)
    assert received == [{("TUN01", "MED01", date(2026, 11, 29)), ("SFX02", "MED01", date(2026, 11, 30))}]


def test_packet_key_uses_utc_day():
    class P:
        clinic_code, medication_code, iso_timestamp = "C", "M", "2026-12-01T00:15:00+01:00"
    assert ingest.packet_key(P) == ("C", "M", date(2026, 11, 30))


def test_agent_bridge_is_an_inactive_placeholder_until_t19():
    class A:
        def __init__(self, t, runway, z):
            self.anomaly_type, self.stock_runway_days, self.z_score = t, runway, z
    surge, stockout = A("EPIDEMIC_SURGE", 20.0, 6.0), A("STOCKOUT_RISK", 2.0, 0.0)
    assert agent_bridge.pick_anomaly_for_agent([surge, stockout]) is stockout
    assert agent_bridge.pick_anomaly_for_agent([]) is None
    assert agent_bridge.on_critical_anomalies([surge]) == ""
