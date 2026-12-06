"""Simulateur réaliste (T13) : rythmes temporels tunisiens, anomalies étiquetées et export CSV.

Deux modes :
  - scenario (défaut, T13 v2) : plusieurs semaines de dispensations par (clinique, médicament),
    avec ramadan, hiver grippal, rythme de la semaine, et des anomalies qui ressemblent à leur type.
    C'est ce mode qui sert au détecteur T14 (moyenne mobile 14 j) et à l'évaluation T15.
  - events (mode d'origine) : N paquets indépendants, utile pour un test de charge rapide.

Exemples :
  python -m simulator.realistic_simulator --dry-run                          # CSV seulement
  python -m simulator.realistic_simulator --from-db --days 30 --end-today    # envoi gRPC
  python -m simulator.realistic_simulator --mode events --from-db --count 1000 --bad 5
Reproductibilité : mêmes --seed, --start et --days => mêmes données et mêmes étiquettes.
"""
import argparse
import csv
import math
import os
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from simulator import scenario as sc

ANOMALY_TYPES = sc.ANOMALY_TYPES
# Date de départ FIXE du mode « events » : avant, datetime.now() rendait chaque exécution différente.
EVENTS_DEFAULT_START = datetime(2026, 11, 2, 7, 30, tzinfo=timezone.utc)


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
    """Mode « events » : génère `count` événements simulés avec étiquettes de vérité terrain."""
    rng = random.Random(seed)
    base_dt = start_dt or EVENTS_DEFAULT_START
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


def write_csv(rows: list[dict], csv_path: Path) -> None:
    """Écrit une liste de dicts (toutes les clés de la 1re ligne) en CSV UTF-8."""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else [])
        writer.writeheader()
        writer.writerows(rows)


def rows_to_packets(rows: list[dict], secret, bad: int = 0):
    """Transforme des lignes en paquets protobuf signés. Les `bad` premiers ont une signature fausse.

    Le mode « events » marque déjà ses lignes avec `bad_signature` ; le mode scénario utilise `bad`.
    """
    from grpc_service import hmac_utils
    from grpc_service import tunihara_pb2 as pb2   # stubs générés : python scripts/gen_proto.py

    for idx, row in enumerate(rows):
        forged = row.get("bad_signature", 0) or idx < bad
        sig = (
            "0" * 64
            if forged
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


def scenario_inputs_from_db():
    """Cliniques (code, gouvernorat), médicaments (code, classe) et moyennes réelles de la base de démo."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django
    django.setup()
    from grpc_service.repository import _model
    clinics = tuple(_model("Clinic").objects.order_by("code").values_list("code", "governorate"))
    meds = tuple(_model("Medication").objects.order_by("code").values_list("code", "therapeutic_class"))
    base = {
        (c, m): avg
        for c, m, avg in _model("MedicationStock").objects.values_list(
            "clinic__code", "medication__code", "avg_daily_dispensation_14d")
        if avg and avg > 0
    }
    return clinics, meds, base


def send(rows: list[dict], target: str, bad: int = 0):
    import grpc
    from grpc_service import hmac_utils
    from grpc_service import tunihara_pb2_grpc as pb2_grpc

    secret = hmac_utils.get_secret()
    with grpc.insecure_channel(target) as channel:
        stub = pb2_grpc.MedGuardServiceStub(channel)
        return stub.StreamDispensation(rows_to_packets(rows, secret, bad=bad))


def sync_stock_from_scenario(day_rows: list[dict]) -> int:
    """Applique en base le stock d'ouverture du scénario (livraisons du lundi, livraisons d'urgence, ruptures
    injectées). Le .proto n'a pas de message « livraison » : sans cela le stock en base ne fait que baisser et
    toute la base finit en rupture. Retourne le nombre de lignes de stock mises à jour."""
    from grpc_service.repository import _model

    Stock = _model("MedicationStock")
    updated = 0
    for r in day_rows:
        updated += Stock.objects.filter(clinic__code=r["clinic_code"], medication__code=r["medication_code"]).update(
            quantity_on_hand=r["stock_start"])
    return updated


def stream_day_by_day(scenario, target: str, bad: int = 0, send_fn=None, sync_fn=None) -> list:
    """Démo live (--from-db) : un flux gRPC par jour, comme la synchronisation quotidienne d'une pharmacie,
    précédé de la mise à jour du stock d'ouverture. Le stock en base suit alors exactement celui du scénario."""
    send_fn, sync_fn = send_fn or send, sync_fn or sync_stock_from_scenario
    events_by_day, rows_by_day = {}, {}
    for e in scenario.events:
        events_by_day.setdefault(e["day"], []).append(e)
    for r in scenario.daily:
        rows_by_day.setdefault(r["day"], []).append(r)
    acks = []
    for day in sorted(rows_by_day):
        sync_fn(rows_by_day[day])
        if events_by_day.get(day):
            acks.append((day, send_fn(events_by_day[day], target, bad=bad if not acks else 0)))
    return acks


def print_day_acks(acks) -> None:
    accepted = sum(a.accepted_count for _, a in acks)
    rejected = sum(a.rejected_count for _, a in acks)
    alert_days = [d for d, a in acks if a.anomaly_triggered]
    threads = [(d, a.agent_thread_id) for d, a in acks if a.agent_thread_id]
    print(f"{len(acks)} flux (1 par jour) : acceptés={accepted} rejetés={rejected} "
          f"jours avec anomalie CRITICAL={len(alert_days)}")
    for d, a in acks:
        if a.rejected_count:
            print(f"  {d} : message={a.message!r}")
    for d, thread_id in threads:
        print(f"  {d} : agent lancé, thread_id={thread_id!r}")


def print_ack(ack):
    print(
        f"acceptés={ack.accepted_count} rejetés={ack.rejected_count} message={ack.message!r} "
        f"anomalie={ack.anomaly_triggered} thread_id={ack.agent_thread_id!r}"
    )


def _filter(items, wanted: str):
    if not wanted:
        return tuple(items)
    keep = set(wanted.split(","))
    return tuple(i for i in items if i[0] in keep)


def run_scenario(a) -> None:
    if a.from_db:
        clinics, meds, base = scenario_inputs_from_db()
    else:
        clinics, meds, base = sc.DEFAULT_CLINICS, sc.DEFAULT_MEDICATIONS, {}
    clinics, meds = _filter(clinics, a.clinics), _filter(meds, a.meds)
    if not clinics or not meds:
        raise SystemExit("Aucune clinique ou aucun médicament retenu (vérifie --clinics / --meds).")

    start = date.fromisoformat(a.start) if a.start else sc.DEFAULT_START
    if a.end_today:
        start = date.today() - timedelta(days=a.days - 1)
    cfg = sc.ScenarioConfig(seed=a.seed, start=start, days=a.days, clinics=clinics,
                            medications=meds, warmup_days=min(a.warmup, a.days), base_daily=base)
    scenario = sc.build_scenario(cfg)

    out = Path(a.csv_out)
    events_csv = out.with_name(out.stem + "_events.csv")
    daily_csv = out.with_name(out.stem + "_daily_labels.csv")
    write_csv(scenario.events, events_csv)
    write_csv(scenario.daily, daily_csv)
    counts = sc.label_counts(scenario)
    print(f"Scénario seed={a.seed} du {start} sur {a.days} j : {len(clinics)} cliniques x {len(meds)} médicaments")
    print(f"  {len(scenario.events)} dispensations -> {events_csv}")
    print(f"  {len(scenario.daily)} jours étiquetés -> {daily_csv}")
    print("  étiquettes : " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))

    if a.dry_run:
        return
    if a.from_db:   # accès à la base : stock synchronisé jour par jour (livraisons du scénario)
        print_day_acks(stream_day_by_day(scenario, a.target, bad=a.bad))
    else:           # serveur distant sans accès base : un seul flux
        print_ack(send(scenario.events, a.target, bad=a.bad))


def run_events(a) -> None:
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

    if not a.dry_run:
        print_ack(send(rows, a.target))


def main():
    p = argparse.ArgumentParser(description="Simulateur réaliste T13 pour Tunihara-MedGuard")
    p.add_argument("--mode", choices=("scenario", "events"), default="scenario")
    p.add_argument("--target", default=os.environ.get("GRPC_TARGET", "localhost:50051"))
    p.add_argument("--clinics", default="", help="codes séparés par des virgules (filtre en mode scénario)")
    p.add_argument("--meds", default="", help="codes séparés par des virgules (filtre en mode scénario)")
    p.add_argument("--from-db", action="store_true", help="lit les codes clinique/médicament en base")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--bad", type=int, default=0, help="nombre de premiers paquets à signature fausse")
    p.add_argument("--csv-out", default="simulator/output/t13_labels.csv")
    p.add_argument("--dry-run", action="store_true", help="génère le CSV sans envoyer au serveur gRPC")
    # mode scénario
    p.add_argument("--start", default="", help=f"premier jour AAAA-MM-JJ (défaut {sc.DEFAULT_START})")
    p.add_argument("--days", type=int, default=120)
    p.add_argument("--warmup", type=int, default=21, help="jours d'historique sans anomalie")
    p.add_argument("--end-today", action="store_true", help="le scénario se termine aujourd'hui (démo live)")
    # mode events
    p.add_argument("--count", type=int, default=200)
    p.add_argument("--anomaly-rate", type=float, default=0.15, help="proportion d'événements anormaux (0.0 à 1.0)")
    p.add_argument("--ramadan", action="store_true")
    p.add_argument("--flu-season", action="store_true")
    a = p.parse_args()

    run_scenario(a) if a.mode == "scenario" else run_events(a)


if __name__ == "__main__":
    main()
