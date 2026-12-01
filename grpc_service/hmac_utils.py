"""Signature HMAC des paquets de dispensation.

Message signé : "clinic_code|medication_code|units_dispensed|iso_timestamp"
Algorithme    : HMAC-SHA256, résultat en hexadécimal.
Secret        : variable d'environnement GRPC_HMAC_SECRET (aucune valeur par défaut).
"""
import hashlib
import hmac
import os


def get_secret() -> bytes:
    secret = os.environ.get("GRPC_HMAC_SECRET", "")
    if not secret:
        raise RuntimeError("GRPC_HMAC_SECRET est vide : ajoute-le dans .env (voir .env.example).")
    return secret.encode("utf-8")


def sign(secret: bytes, clinic_code: str, medication_code: str, units: int, iso_timestamp: str) -> str:
    msg = f"{clinic_code}|{medication_code}|{units}|{iso_timestamp}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def verify(secret: bytes, clinic_code: str, medication_code: str, units: int,
           iso_timestamp: str, signature: str) -> bool:
    expected = sign(secret, clinic_code, medication_code, units, iso_timestamp)
    # compare_digest : comparaison en temps constant (évite les attaques par chronométrage)
    return hmac.compare_digest(expected, signature or "")
