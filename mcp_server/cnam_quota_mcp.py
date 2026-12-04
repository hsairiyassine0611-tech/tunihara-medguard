"""CNAMQuotaMCP — serveur MCP du Track 5 : donne à l'agent les quotas et stocks CNAM réels.

Resources (lecture) : quota-policy d'un gouvernorat, stock d'une clinique, ruptures critiques.
Tools (calcul déterministe) : find_inter_clinic_surplus, compute_transfer_allocation, check_cnam_quota.
Prompt : shortage_triage. Toutes les décisions chiffrées viennent d'ici, jamais du LLM.
Lancement : python -m mcp_server.cnam_quota_mcp  → http://<hôte>:8001/mcp (streamable HTTP).
"""
import math
import os

import django

# 1) Le serveur MCP est un programme séparé de Django : il doit charger Django lui-même
#    pour pouvoir lire la base (les modèles Clinic, MedicationStock...).
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from asgiref.sync import sync_to_async  # noqa: E402  (importé après django.setup())
from django.db.models import Count, F, Sum  # noqa: E402
from mcp.server.fastmcp import FastMCP  # noqa: E402  (mcp 1.30 : ne pas passer en 2.x)

from backend.tunisovereign_core.models import Clinic, Governorate, MedicationStock  # noqa: E402

# 2) Le serveur. 0.0.0.0 = accessible depuis les autres conteneurs Docker ; port 8001.
mcp = FastMCP("CNAMQuotaMCP", host="0.0.0.0", port=8001)

# 3) Seuils de la Table 2 du PDF (Track 5) et règles de transfert.
ALERT_RULES = {"z_score_medium": 1.8, "z_score_critical": 3.0, "runway_critical_days": 5}
RUNWAY_CRITICAL_DAYS = ALERT_RULES["runway_critical_days"]  # une seule source pour le seuil de 5 jours
TARGET_RUNWAY_DAYS = 14   # après transfert, la clinique receveuse doit tenir 14 jours
DONOR_SAFETY_DAYS = 14    # une clinique donneuse garde toujours 14 jours de stock pour elle
QUOTA_HORIZON_DAYS = 7    # quota CNAM d'un transfert = 7 jours de quota journalier du receveur


def _stock(clinic_code: str, medication_code: str) -> MedicationStock:
    stock = (MedicationStock.objects.select_related("clinic", "medication")
             .filter(clinic__code=clinic_code, medication__code=medication_code).first())
    if stock is None:
        raise ValueError(f"Aucun stock de {medication_code} dans la clinique {clinic_code}")
    return stock


def _donor_available(stock: MedicationStock) -> int:
    """Unités qu'une clinique peut céder sans descendre sous ses 14 jours de sécurité."""
    return max(0, stock.quantity_on_hand - math.ceil(DONOR_SAFETY_DAYS * stock.avg_daily_dispensation_14d))


# --- Resources -----------------------------------------------------------------------------
@mcp.resource("cnam://governorate/{governorate}/quota-policy")
async def get_quota_policy(governorate: str) -> dict:
    """Quota CNAM journalier par médicament dans un gouvernorat + règles d'alerte."""
    # Validation : on refuse un gouvernorat qui n'existe pas en Tunisie.
    if governorate not in Governorate.values:
        raise ValueError(f"Gouvernorat inconnu : {governorate}")

    # 4) MCP est asynchrone, mais l'ORM Django est synchrone : on met la requête
    #    dans une fonction normale, exécutée via sync_to_async.
    def query():
        return list(
            MedicationStock.objects.filter(clinic__governorate=governorate)
            .values("medication__code", "medication__dci_name", "medication__therapeutic_class")
            .annotate(total_daily_quota=Sum("daily_quota_limit"), clinics=Count("clinic"))
            .order_by("medication__code")
        )

    return {"governorate": governorate, "alert_rules": ALERT_RULES,
            "medications": await sync_to_async(query)()}


@mcp.resource("cnam://clinic/{clinic_code}/stock")
async def get_clinic_stock(clinic_code: str) -> dict:
    """Stock de chaque médicament d'une clinique, avec le nombre de jours restants (runway)."""
    def query():
        clinic = Clinic.objects.filter(code=clinic_code).first()
        if clinic is None:
            raise ValueError(f"Clinique inconnue : {clinic_code}")
        stocks = clinic.stocks.select_related("medication").order_by("medication__code")
        return {
            "clinic_code": clinic.code, "clinic_name": clinic.name, "governorate": clinic.governorate,
            "stocks": [{"medication_code": s.medication.code, "dci_name": s.medication.dci_name,
                        "quantity_on_hand": s.quantity_on_hand, "daily_quota_limit": s.daily_quota_limit,
                        "avg_daily_dispensation_14d": s.avg_daily_dispensation_14d,
                        "runway_days": s.runway_days} for s in stocks],
        }
    return await sync_to_async(query)()


@mcp.resource("cnam://medicines/critical-shortages")
async def get_critical_shortages() -> dict:
    """Tous les stocks qui tiennent moins de 5 jours au rythme des 14 derniers jours (Table 2)."""
    def query():
        stocks = (MedicationStock.objects
                  .filter(avg_daily_dispensation_14d__gt=0,
                          quantity_on_hand__lt=RUNWAY_CRITICAL_DAYS * F("avg_daily_dispensation_14d"))
                  .select_related("clinic", "medication"))
        rows = [{"clinic_code": s.clinic.code, "governorate": s.clinic.governorate,
                 "medication_code": s.medication.code, "quantity_on_hand": s.quantity_on_hand,
                 "runway_days": s.runway_days} for s in stocks]
        return sorted(rows, key=lambda r: r["runway_days"])  # le plus urgent d'abord
    shortages = await sync_to_async(query)()
    return {"runway_critical_days": RUNWAY_CRITICAL_DAYS, "count": len(shortages), "shortages": shortages}


# --- Tools ----------------------------------------------------------------------------------
@mcp.tool()
async def find_inter_clinic_surplus(medication_code: str, governorate: str, exclude_clinic_code: str = "") -> dict:
    """Cliniques qui peuvent céder ce médicament, même gouvernorat d'abord, puis par surplus décroissant."""
    def query():
        stocks = (MedicationStock.objects.select_related("clinic")
                  .filter(medication__code=medication_code).exclude(clinic__code=exclude_clinic_code))
        candidates = [{"clinic_code": s.clinic.code, "clinic_name": s.clinic.name,
                       "governorate": s.clinic.governorate, "available_units": _donor_available(s),
                       "same_governorate": s.clinic.governorate == governorate}
                      for s in stocks if _donor_available(s) > 0]
        return sorted(candidates, key=lambda c: (not c["same_governorate"], -c["available_units"]))
    candidates = await sync_to_async(query)()
    return {"medication_code": medication_code, "count": len(candidates), "candidates": candidates}


@mcp.tool()
async def compute_transfer_allocation(medication_code: str, from_clinic_code: str, to_clinic_code: str) -> dict:
    """Quantité à transférer pour que le receveur tienne 14 jours, dans la limite de ce que le donneur peut céder.

    Le quota CNAM n'est volontairement PAS appliqué ici : c'est check_cnam_quota qui le vérifie,
    et l'agent re-planifie (plafonne) si le quota est dépassé.
    """
    def query():
        receiver, donor = _stock(to_clinic_code, medication_code), _stock(from_clinic_code, medication_code)
        units_needed = max(0, math.ceil(TARGET_RUNWAY_DAYS * receiver.avg_daily_dispensation_14d)
                           - receiver.quantity_on_hand)
        donor_available = _donor_available(donor)
        return {"medication_code": medication_code, "from_clinic_code": from_clinic_code,
                "to_clinic_code": to_clinic_code, "units_needed": units_needed,
                "donor_available_units": donor_available,
                "recommended_units": min(units_needed, donor_available),
                "max_quota_units": receiver.daily_quota_limit * QUOTA_HORIZON_DAYS}
    return await sync_to_async(query)()


@mcp.tool()
def check_cnam_quota(units: int, max_quota: int) -> dict:
    """Vérifie qu'une quantité respecte le quota CNAM (règle reprise on-chain par le contrat)."""
    if units < 0 or max_quota <= 0:
        raise ValueError("units doit être >= 0 et max_quota > 0")
    return {"units": units, "max_quota": max_quota, "within_quota": units <= max_quota,
            "utilization_ratio": round(units / max_quota, 4)}


# --- Prompt ---------------------------------------------------------------------------------
@mcp.prompt()
def shortage_triage(clinic_code: str, medication_code: str) -> str:
    """Consigne système de l'agent pour une pénurie dans une clinique."""
    return (
        f"Tu es l'agent Tunihara-MedGuard de la CNAM. La clinique {clinic_code} manque de {medication_code}. "
        "Utilise uniquement les chiffres des outils MCP : ne jamais inventer un stock ou un quota. "
        "Choisis la clinique donneuse la plus proche (même gouvernorat d'abord) qui a assez de surplus, "
        "et n'autorise jamais un transfert qui dépasse le quota CNAM. "
        "Aucune donnée médicale de patient ne doit apparaître dans ta réponse."
    )


if __name__ == "__main__":
    # streamable-http : l'agent parlera au serveur en HTTP sur http://mcp:8001/mcp
    mcp.run(transport="streamable-http")
