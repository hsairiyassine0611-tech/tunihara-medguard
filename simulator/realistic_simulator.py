"""Simulateur réaliste (T13) : rythmes temporels tunisiens, anomalies étiquetées et export CSV."""
import argparse
import csv
import math
import os
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import grpc

from grpc_service import hmac_utils
from grpc_service import tunihara_pb2 as pb2
from grpc_service import tunihara_pb2_grpc as pb2_grpc


ANOMALY_TYPES = (
    "EPIDEMIC_SURGE",
    "HOARDING",
    "DUPLICATE_PRESCRIPTION",
    "STOCKOUT_RISK",
)


def time_factor(dt: datetime, ramadan: bool = False, flu_season: bool = False) -> float:
    """Calcule un multiplicateur réaliste selon l'heure, le jour (vendredi/dimanche) et la saison."""
    hour = dt.hour + dt.minute / 60.0
    # Pic d'activité en matinée (9h-11h) et léger rebond en fin d'après-midi (15h-17h)
    diurnal = 0.65 + 0.45 * math.exp(-((hour - 10.0) ** 2) / 10.0) + 0.20 * math.exp(-((hour - 16.0) ** 2) / 8.0)

    weekday = dt.weekday()  # 0=lundi ... 4=vendredi, 5=samedi, 6=dimanche
    if weekday == 4:        # Vendredi : baisse en milieu de journée (12h-14h)
        day_factor = 0.78 if 12.0 <= hour <= 14.5 else 0.90
    elif weekday == 6:      # Dimanche : activité réduite en Tunisie
        day_factor = 0.55
    elif weekday == 5:      # Samedi : activité modérée
        day_factor = 0.80
    else:
        day_factor = 1.05

    season_factor = 1.0
    if flu_season:
        season_factor *= 1.25
    if ramadan:
        # Décalage d'activité vers la fin d'après-midi / soirée
        ramadan_shift = 1.25 if (15.5 <= hour <= 22.5) else 0.65
        season_factor *= ramadan_shift

    return max(0.2, round(diurnal * day_factor * season_factor, 4))


def build_dataset(
    clinics: list[str],
    meds: list[str],
    count: int,
    anomaly_rate: float,
    bad: int,
    seed: int = 42,
    ramadan: bool = False,
    flu_season: bool = False,
    start_dt: datetime | None = None,
):
    """Génère `count` événements simulés avec étiquettes de vérité terrain."""
    rng = random.Random(seed)
    base_dt = start_dt or datetime.now(timezone.utc) - timedelta(hours=max(1, count // 20))
    step_minutes = max(1, (24 * 60) // max(1, min(count, 288)))

    rows = []
    for idx in range(count):
        clinic = rng.choice(clinics)
        med = rng.choice(meds)
        dt = base_dt + timedelta(minutes=idx * step_minutes)
        factor = time_factor(dt, ramadan=ramadan, flu_season=flu_season)

        base_units = max(1, int(round(rng.uniform(2, 8) * factor)))
        is_anomaly = 0
        anomaly_type = "NONE"
        severity_hint = "LOW"
        units = base_units

        if rng.random() < anomaly_rate:
            is_anomaly = 1
            anomaly_type = rng.choice(ANOMALY_TYPES)
            if anomaly_type == "EPIDEMIC_SURGE":
                units = max(base_units * 3, rng.randint(18, 35))
                severity_hint = "CRITICAL"
            elif anomaly_type == "HOARDING":
                units = max(base_units * 4, rng.randint(25, 45))
                severity_hint = "CRITICAL"
            elif anomaly_type == "DUPLICATE_PRESCRIPTION":
                units = max(base_units * 2, rng.randint(10, 18))
                severity_hint = "MEDIUM"
            elif anomaly_type == "STOCKOUT_RISK":
                units = max(base_units * 3, rng.randint(15, 30))
                severity_hint = "CRITICAL"

        ts = dt.isoformat()
        rows.append({
            "index": idx,
            "clinic_code": clinic,
            "medication_code": med,
            "units_dispensed": units,
            "iso_timestamp": ts,
            "time_factor": factor,
            "is_anomaly": is_anomaly,
            "anomaly_type": anomaly_type,
            "severity_hint": severity_hint,
            "bad_signature": 1 if idx < bad else 0,
        })

    return rows


def write_labels_csv(rows: list[dict], csv_path: Path) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "index",
        "clinic_code",
        "medication_code",
        "units_dispensed",
        "iso_timestamp",
        "time_factor",
        "is_anomaly",
        "anomaly_type",
        "severity_hint",
        "bad_signature",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def rows_to_packets(rows: list[dict], secret: str):
    for row in rows:
        sig = (
            "0" * 64
            if row["bad_signature"]
            else hmac_utils.sign(
                secret,
                row["clinic_code"],
                row["medication_code"],
                row["units_dispensed"],
                row["iso_timestamp"],
            )
        )
        yield pb2.DispensationPacket(
            clinic_code=row["clinic_code"],
            medication_code=row["medication_code"],
            units_dispensed=int(row["units_dispensed"]),
            iso_timestamp=row["iso_timestamp"],
            signature_hmac=sig,
        )


def codes_from_db():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django
    django.setup()
    from grpc_service.repository import DjangoRepository
    return DjangoRepository().list_codes()


def main():
    p = argparse.ArgumentParser(description="Simulateur réaliste T13 pour Tunihara-MedGuard")
    p.add_argument("--target", default=os.environ.get("GRPC_TARGET", "localhost:50051"))
    p.add_argument("--clinics", default="")
    p.add_argument("--meds", default="")
    p.add_argument("--from-db", action="store_true", help="lit les codes clinique/médicament en base")
    p.add_argument("--count", type=int, default=200)
    p.add_argument("--anomaly-rate", type=float, default=0.15, help="proportion d'événements anormaux (0.0 à 1.0)")
    p.add_argument("--bad", type=int, default=0, help="nombre de premiers paquets à signature fausse")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--ramadan", action="store_true")
    p.add_argument("--flu-season", action="store_true")
    p.add_argument("--csv-out", default="simulator/output/t13_labels.csv")
    p.add_argument("--dry-run", action="store_true", help="génère le CSV sans envoyer au serveur gRPC")
    a = p.parse_args()

    clinics, meds = codes_from_db() if a.from_db else (a.clinics.split(","), a.meds.split(","))
    if not clinics or not meds or "" in clinics + meds:
        raise SystemExit("Donne --clinics et --meds, ou utilise --from-db.")

    rows = build_dataset(
        clinics=clinics,
        meds=meds,
        count=a.count,
        anomaly_rate=a.anomaly_rate,
        bad=a.bad,
        seed=a.seed,
        ramadan=a.ramadan,
        flu_season=a.flu_season,
    )
    csv_path = Path(a.csv_out)
    write_labels_csv(rows, csv_path)
    anomaly_total = sum(r["is_anomaly"] for r in rows)
    print(f"CSV généré : {csv_path} ({len(rows)} lignes, {anomaly_total} anomalies injectées, seed={a.seed})")

    if a.dry_run:
        return

    secret = hmac_utils.get_secret()
    with grpc.insecure_channel(a.target) as channel:
        stub = pb2_grpc.MedGuardServiceStub(channel)
        ack = stub.StreamDispensation(rows_to_packets(rows, secret))
    print(
        f"acceptés={ack.accepted_count} rejetés={ack.rejected_count} message={ack.message!r} "
        f"anomalie={ack.anomaly_triggered} thread_id={ack.agent_thread_id!r}"
    )


if __name__ == "__main__":
    main()
