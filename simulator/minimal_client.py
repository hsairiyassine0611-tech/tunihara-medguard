"""Simulateur minimal (T12) : envoie N paquets signés au serveur gRPC.

Exemples :
  python -m simulator.minimal_client --from-db --count 1000
  python -m simulator.minimal_client --clinics TUN01,SFX02 --meds MED01 --count 100 --bad 5
"""
import argparse
import os
import random
from datetime import datetime, timezone

import grpc

from grpc_service import hmac_utils
from grpc_service import tunihara_pb2 as pb2
from grpc_service import tunihara_pb2_grpc as pb2_grpc


def make_packets(clinics, meds, count, bad, secret, seed=42):
    rng = random.Random(seed)            # graine fixe : mêmes choix à chaque exécution
    for i in range(count):
        clinic, med = rng.choice(clinics), rng.choice(meds)
        units = rng.randint(1, 5)
        ts = datetime.now(timezone.utc).isoformat()
        sig = hmac_utils.sign(secret, clinic, med, units, ts)
        if i < bad:                       # les `bad` premiers paquets ont une signature fausse
            sig = "0" * 64
        yield pb2.DispensationPacket(clinic_code=clinic, medication_code=med, units_dispensed=units,
                                     iso_timestamp=ts, signature_hmac=sig)


def codes_from_db():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django
    django.setup()
    from grpc_service.repository import DjangoRepository
    return DjangoRepository().list_codes()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--target", default=os.environ.get("GRPC_TARGET", "localhost:50051"))
    p.add_argument("--clinics", default="")
    p.add_argument("--meds", default="")
    p.add_argument("--from-db", action="store_true", help="lit les codes clinique/médicament en base")
    p.add_argument("--count", type=int, default=100)
    p.add_argument("--bad", type=int, default=0, help="nombre de paquets à signature fausse")
    a = p.parse_args()

    clinics, meds = codes_from_db() if a.from_db else (a.clinics.split(","), a.meds.split(","))
    if not clinics or not meds or "" in clinics + meds:
        raise SystemExit("Donne --clinics et --meds, ou utilise --from-db.")
    secret = hmac_utils.get_secret()

    with grpc.insecure_channel(a.target) as channel:
        stub = pb2_grpc.MedGuardServiceStub(channel)
        ack = stub.StreamDispensation(make_packets(clinics, meds, a.count, a.bad, secret))
    print(f"acceptés={ack.accepted_count} rejetés={ack.rejected_count} message={ack.message!r} "
          f"anomalie={ack.anomaly_triggered} thread_id={ack.agent_thread_id!r}")


if __name__ == "__main__":
    main()
