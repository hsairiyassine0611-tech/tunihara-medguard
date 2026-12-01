"""Tests T12 : HMAC, ingestion, accusé, rupture. Pas de base de données :
un dépôt en mémoire remplace Django, mais le serveur gRPC et le protobuf sont réels."""
from datetime import datetime, timezone

import grpc
import pytest

from grpc_service import hmac_utils, ingest

SECRET = b"secret-de-test"


class FakeRepo:
    def __init__(self):
        self.events = []   # (clinic, med, units, at, stock_after)
        self.stock = {("TUN01", "MED01"): 100, ("SFX02", "MED01"): 8}
        self.avg = {("TUN01", "MED01"): 2.0, ("SFX02", "MED01"): 4.0}
        self.medications = {"MED01", "MED02"}   # MED02 existe mais n'a aucun stock

    def record_dispensation(self, clinic, med, units, at):
        if clinic not in {c for c, _ in self.stock}:
            raise ingest.UnknownClinic(clinic)
        if med not in self.medications:
            raise ingest.UnknownMedication(med)
        if (clinic, med) not in self.stock:
            raise ingest.UnknownStock(f"{clinic}/{med}")
        after = max(0, self.stock[(clinic, med)] - units)
        self.events.append((clinic, med, units, at, after))
        self.stock[(clinic, med)] = after
        return after

    def get_stock_snapshot(self, clinic, med):
        if (clinic, med) not in self.stock:
            raise LookupError
        return self.stock[(clinic, med)], self.avg[(clinic, med)]


def make_packet(pb2, clinic="TUN01", med="MED01", units=2, secret=SECRET, ts=None, sig=None):
    ts = ts or datetime.now(timezone.utc).isoformat()
    sig = sig if sig is not None else hmac_utils.sign(secret, clinic, med, units, ts)
    return pb2.DispensationPacket(clinic_code=clinic, medication_code=med, units_dispensed=units,
                                  iso_timestamp=ts, signature_hmac=sig)


@pytest.fixture
def grpc_env():
    from grpc_service import tunihara_pb2 as pb2, tunihara_pb2_grpc as pb2_grpc
    from grpc_service.server import build_server
    repo = FakeRepo()
    server, port = build_server(repo, SECRET, address="localhost:0")
    server.start()
    channel = grpc.insecure_channel(f"localhost:{port}")
    yield pb2, pb2_grpc.MedGuardServiceStub(channel), repo
    channel.close()
    server.stop(0)


# ---------- HMAC ----------
def test_hmac_valid_and_tampered():
    ts = "2026-11-29T10:00:00+00:00"
    sig = hmac_utils.sign(SECRET, "TUN01", "MED01", 2, ts)
    assert hmac_utils.verify(SECRET, "TUN01", "MED01", 2, ts, sig)
    assert not hmac_utils.verify(SECRET, "TUN01", "MED01", 3, ts, sig)   # quantité modifiée
    assert not hmac_utils.verify(b"autre", "TUN01", "MED01", 2, ts, sig)
    assert not hmac_utils.verify(SECRET, "TUN01", "MED01", 2, ts, "")


def test_missing_secret_fails_fast(monkeypatch):
    monkeypatch.delenv("GRPC_HMAC_SECRET", raising=False)
    with pytest.raises(RuntimeError):
        hmac_utils.get_secret()


# ---------- classification ----------
@pytest.mark.parametrize("stock,avg,expected", [
    (4, 1.0, "CRITICAL"),      # 4 jours < 5
    (7, 1.0, "MEDIUM"),        # 7 jours
    (50, 1.0, "LOW"),
    (10, 0, "LOW"),            # moyenne inconnue
    (10, None, "LOW"),
])
def test_classify_runway(stock, avg, expected):
    assert ingest.classify_runway(stock, avg)[1] == expected


def test_unknown_average_gives_runway_9999():
    assert ingest.classify_runway(10, 0) == (9999.0, "LOW")


# ---------- gRPC bout en bout ----------
def test_stream_accepts_valid_packets(grpc_env):
    pb2, stub, repo = grpc_env
    ack = stub.StreamDispensation(iter([make_packet(pb2) for _ in range(10)]))
    assert ack.accepted_count == 10 and ack.rejected_count == 0 and ack.message == "ok"
    assert len(repo.events) == 10
    assert repo.stock[("TUN01", "MED01")] == 100 - 10 * 2   # le stock diminue
    assert repo.events[-1][4] == 80                          # stock_after du dernier événement


def test_1000_packets_1000_rows(grpc_env):
    pb2, stub, repo = grpc_env
    ack = stub.StreamDispensation(iter([make_packet(pb2, units=1) for _ in range(1000)]))
    assert ack.accepted_count == 1000
    assert len(repo.events) == 1000


def test_bad_hmac_rejected_and_not_stored(grpc_env):
    pb2, stub, repo = grpc_env
    packets = [make_packet(pb2), make_packet(pb2, sig="f" * 64), make_packet(pb2, secret=b"mauvais")]
    ack = stub.StreamDispensation(iter(packets))
    assert (ack.accepted_count, ack.rejected_count) == (1, 2)
    assert "bad_signature=2" in ack.message
    assert len(repo.events) == 1


def test_four_bad_out_of_ten(grpc_env):
    pb2, stub, repo = grpc_env
    packets = [make_packet(pb2, sig="0" * 64) for _ in range(4)] + [make_packet(pb2) for _ in range(6)]
    ack = stub.StreamDispensation(iter(packets))
    assert (ack.accepted_count, ack.rejected_count) == (6, 4)


def test_invalid_quantity_unknown_codes_bad_date(grpc_env):
    pb2, stub, repo = grpc_env
    packets = [
        make_packet(pb2, units=0),
        make_packet(pb2, units=-3),
        make_packet(pb2, clinic="XXX"),
        make_packet(pb2, med="MEDXX"),
        make_packet(pb2, ts="pas-une-date"),
        make_packet(pb2),
    ]
    ack = stub.StreamDispensation(iter(packets))
    assert (ack.accepted_count, ack.rejected_count) == (1, 5)


def test_missing_stock_row_rejected_without_crashing_the_stream(grpc_env):
    pb2, stub, repo = grpc_env
    packets = [make_packet(pb2, med="MED02"), make_packet(pb2)]   # MED02 sans ligne de stock
    ack = stub.StreamDispensation(iter(packets))
    assert (ack.accepted_count, ack.rejected_count) == (1, 1)
    assert "unknown_stock=1" in ack.message


def test_over_stock_is_accepted_and_stock_stops_at_zero(grpc_env):
    pb2, stub, repo = grpc_env
    ack = stub.StreamDispensation(iter([make_packet(pb2, clinic="SFX02", units=5) for _ in range(5)]))
    assert (ack.accepted_count, ack.rejected_count) == (5, 0)
    assert repo.stock[("SFX02", "MED01")] == 0               # jamais négatif
    assert [e[2] for e in repo.events] == [5, 5, 5, 5, 5]    # units_dispensed gardé tel que reçu
    assert [e[4] for e in repo.events] == [3, 0, 0, 0, 0]    # stock_after


def test_naive_timestamp_treated_as_utc():
    assert ingest.parse_timestamp("2026-11-29T10:00:00").tzinfo is not None


def test_evaluate_shortage(grpc_env):
    pb2, stub, _ = grpc_env
    r = stub.EvaluateClinicShortage(pb2.ClinicShortageRequest(clinic_code="SFX02", medication_code="MED01"))
    assert r.severity == "CRITICAL" and r.stock_runway_days == pytest.approx(2.0) and r.current_stock == 8
    r = stub.EvaluateClinicShortage(pb2.ClinicShortageRequest(clinic_code="TUN01", medication_code="MED01"))
    assert r.severity == "LOW"


def test_evaluate_shortage_unknown_returns_not_found(grpc_env):
    pb2, stub, _ = grpc_env
    with pytest.raises(grpc.RpcError) as e:
        stub.EvaluateClinicShortage(pb2.ClinicShortageRequest(clinic_code="NOPE", medication_code="MED01"))
    assert e.value.code() == grpc.StatusCode.NOT_FOUND


def test_hook_fills_ack_for_t14_t16():
    from grpc_service import tunihara_pb2 as pb2, tunihara_pb2_grpc as pb2_grpc
    from grpc_service.server import build_server
    server, port = build_server(FakeRepo(), SECRET, address="localhost:0",
                                on_batch_done=lambda n: (True, "thread-abc"))
    server.start()
    with grpc.insecure_channel(f"localhost:{port}") as ch:
        ack = pb2_grpc.MedGuardServiceStub(ch).StreamDispensation(iter([make_packet(pb2)]))
    server.stop(0)
    assert ack.anomaly_triggered is True and ack.agent_thread_id == "thread-abc"
