"""Tests du serveur CNAMQuotaMCP, appelé en mémoire (même code que via HTTP)."""
import asyncio
import json

import pytest
from asgiref.sync import sync_to_async
from django.core.management import call_command
from django.db import connections

from backend.tunisovereign_core.models import MedicationStock
from mcp_server.cnam_quota_mcp import mcp

# transaction=True : le serveur lit la base depuis un autre thread (sync_to_async), il doit voir les données.
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def seeded(monkeypatch):
    monkeypatch.setenv("DEMO_USER_PASSWORD", "test-only-pass")
    call_command("seed_medguard")
    yield
    # close the DB connection opened by sync_to_async's worker thread, or the test DB cannot be dropped
    asyncio.run(sync_to_async(connections.close_all)())


def read(uri):
    return json.loads(asyncio.run(mcp.read_resource(uri))[0].content)


def call(tool, **args):
    out = asyncio.run(mcp.call_tool(tool, args))
    return out if isinstance(out, dict) else json.loads(out[0].text)


def test_quota_policy_lists_medications_and_table2_rules():
    policy = read("cnam://governorate/Sfax/quota-policy")
    assert policy["alert_rules"] == {"z_score_medium": 1.8, "z_score_critical": 3.0, "runway_critical_days": 5}
    assert {m["medication__code"] for m in policy["medications"]} >= {"MET-850", "INS-GLA"}
    with pytest.raises(Exception, match="Gouvernorat inconnu"):
        read("cnam://governorate/Paris/quota-policy")


def test_clinic_stock_and_unknown_clinic():
    stock = read("cnam://clinic/SFX-HR-01/stock")
    assert stock["governorate"] == "Sfax" and len(stock["stocks"]) == 8
    with pytest.raises(Exception, match="Clinique inconnue"):
        read("cnam://clinic/XXX/stock")


def test_critical_shortage_appears_when_runway_below_5_days():
    assert read("cnam://medicines/critical-shortages")["count"] == 0
    MedicationStock.objects.filter(clinic__code="KAS-HR-01", medication__code="INS-GLA").update(
        quantity_on_hand=20, avg_daily_dispensation_14d=10.0)  # 2 jours
    shortages = read("cnam://medicines/critical-shortages")
    assert shortages["count"] == 1 and shortages["shortages"][0]["runway_days"] == 2.0


def test_surplus_excludes_requester_prefers_same_governorate_and_keeps_safety_stock():
    MedicationStock.objects.filter(medication__code="INS-GLA", clinic__code="SFX-CNAM-02").update(
        quantity_on_hand=1000, avg_daily_dispensation_14d=10.0)  # 1000 - 14*10 = 860 cessibles
    result = call("find_inter_clinic_surplus", medication_code="INS-GLA", governorate="Sfax",
                  exclude_clinic_code="SFX-HR-01")
    codes = [c["clinic_code"] for c in result["candidates"]]
    assert "SFX-HR-01" not in codes and codes[0] == "SFX-CNAM-02"
    assert result["candidates"][0]["available_units"] == 860


def test_allocation_targets_14_days_within_donor_surplus_and_ignores_quota():
    MedicationStock.objects.filter(clinic__code="KAS-HR-01", medication__code="INS-GLA").update(
        quantity_on_hand=20, avg_daily_dispensation_14d=10.0, daily_quota_limit=10)
    MedicationStock.objects.filter(clinic__code="GAF-HR-01", medication__code="INS-GLA").update(
        quantity_on_hand=500, avg_daily_dispensation_14d=10.0)
    a = call("compute_transfer_allocation", medication_code="INS-GLA",
             from_clinic_code="GAF-HR-01", to_clinic_code="KAS-HR-01")
    assert a["units_needed"] == 120 and a["donor_available_units"] == 360
    assert a["recommended_units"] == 120 and a["max_quota_units"] == 70  # 7 jours x 10 : l'agent devra plafonner


def test_check_cnam_quota():
    assert call("check_cnam_quota", units=120, max_quota=100)["within_quota"] is False
    assert call("check_cnam_quota", units=70, max_quota=70)["within_quota"] is True
    with pytest.raises(Exception):
        call("check_cnam_quota", units=-1, max_quota=100)


def test_prompt_forbids_invented_numbers():
    text = asyncio.run(mcp.get_prompt("shortage_triage", {"clinic_code": "KAS-HR-01",
                                                          "medication_code": "INS-GLA"})).messages[0].content.text
    assert "KAS-HR-01" in text and "inventer" in text
