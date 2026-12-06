"""Logique métier d'ingestion, indépendante de gRPC et de Django (donc testable seule).

Un `repository` doit fournir :
    record_dispensation(clinic_code, medication_code, units, occurred_at) -> stock_after
        crée l'événement ET met à jour le stock ;
        lève UnknownClinic / UnknownMedication / UnknownStock
    get_stock_snapshot(clinic_code, medication_code) -> (stock:int, avg_daily_14d:float|None)
"""
from dataclasses import dataclass
from datetime import datetime, timezone

from . import hmac_utils

RUNWAY_CRITICAL_DAYS = 5.0    # sujet DS2, Track 5 : runway < 5 j => CRITICAL
RUNWAY_MEDIUM_DAYS = 10.0
RUNWAY_UNKNOWN = 9999.0


class UnknownClinic(LookupError):
    pass


class UnknownMedication(LookupError):
    pass


class UnknownStock(LookupError):
    """Clinique et médicament existent, mais aucune ligne de stock pour ce couple."""


@dataclass
class PacketResult:
    accepted: bool
    reason: str = ""          # vide si accepté


def parse_timestamp(iso_timestamp: str) -> datetime:
    dt = datetime.fromisoformat(iso_timestamp)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def process_packet(packet, repo, secret: bytes) -> PacketResult:
    """Valide un paquet (HMAC, quantité, date) puis l'enregistre."""
    if not hmac_utils.verify(secret, packet.clinic_code, packet.medication_code,
                             packet.units_dispensed, packet.iso_timestamp, packet.signature_hmac):
        return PacketResult(False, "bad_signature")
    if packet.units_dispensed <= 0:
        return PacketResult(False, "invalid_quantity")
    try:
        occurred_at = parse_timestamp(packet.iso_timestamp)
    except ValueError:
        return PacketResult(False, "bad_timestamp")
    try:
        repo.record_dispensation(packet.clinic_code, packet.medication_code,
                                 packet.units_dispensed, occurred_at)
    except UnknownClinic:
        return PacketResult(False, "unknown_clinic")
    except UnknownMedication:
        return PacketResult(False, "unknown_medication")
    except UnknownStock:
        return PacketResult(False, "unknown_stock")
    return PacketResult(True)


def packet_key(packet) -> tuple:
    """(clinic_code, medication_code, jour UTC) d'un paquet accepté : ce que le détecteur T14 doit évaluer."""
    day = parse_timestamp(packet.iso_timestamp).astimezone(timezone.utc).date()
    return packet.clinic_code, packet.medication_code, day


def classify_runway(stock: int, avg_daily_14d) -> tuple[float, str]:
    """Retourne (runway_en_jours, sévérité)."""
    if not avg_daily_14d or avg_daily_14d <= 0:
        return RUNWAY_UNKNOWN, "LOW"
    runway = stock / avg_daily_14d
    if runway < RUNWAY_CRITICAL_DAYS:
        return runway, "CRITICAL"
    if runway < RUNWAY_MEDIUM_DAYS:
        return runway, "MEDIUM"
    return runway, "LOW"
