"""Tests de l'API GraphQL /graphql/ (T01) — la preuve que T01 fonctionne.

CE QUI EST VÉRIFIÉ (côté métier)
    - Sécurité : sans token JWT valide, aucune donnée CNAM n'est lisible.
    - Rôles    : le pharmacien voit les stocks mais pas les alertes régionales ;
                 l'auditeur voit toute la chaîne alerte -> agent -> transfert -> reçu blockchain.
    - Confidentialité : les patients ne sont pas exposés.
    - Performance : le nombre de requêtes SQL ne grandit pas avec le nombre de cliniques
      (test anti-N+1, critère noté par le prof).

LIAISONS AVEC LES AUTRES FICHIERS
    - schema_graphql.py / graphql_view.py : le code testé.
    - models.py         : on crée des alertes, exécutions d'agent, transferts et reçus de test.
    - seed_medguard.py  : remplit la base de test (12 cliniques, 8 médicaments, 4 utilisateurs).
    - security.py       : RefreshToken fabrique de vrais tokens JWT, comme lors d'un login.
"""
import itertools
import json

import pytest
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from rest_framework_simplejwt.tokens import RefreshToken

from backend.tunisovereign_core.models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    Clinic,
    Medication,
    MedicationStock,
    OnChainZKReceipt,
    StakeholderUser,
    TransferOrder,
)

pytestmark = pytest.mark.django_db

# Requête imbriquée complète, celle que le dashboard (T03) utilisera :
# clinique -> stocks -> médicament, et clinique -> alertes -> agent -> reçu / transfert.
NESTED_QUERY = """
{
  clinics {
    code name governorate
    stocks { quantityOnHand runwayDays medication { code dciName } }
    anomalies {
      severity zScore medication { code }
      agentExecutions {
        threadId finalRecommendation
        zkReceipt { txHash blockNumber }
        transferOrder { quantity status fromClinic { code } toClinic { code } }
      }
    }
  }
}
"""

_seq = itertools.count()


@pytest.fixture(autouse=True)
def seeded(monkeypatch):
    """Avant chaque test : base remplie avec les données de démo (seed_medguard)."""
    monkeypatch.setenv("DEMO_USER_PASSWORD", "test-only-pass")
    call_command("seed_medguard")


def gql(query, username=None, token=None):
    """Envoie une requête GraphQL avec un VRAI token JWT, exactement comme le fera le dashboard."""
    headers = {}
    if username:
        token = str(RefreshToken.for_user(StakeholderUser.objects.get(username=username)).access_token)
    if token:
        headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    r = Client().post("/graphql/", json.dumps({"query": query}), content_type="application/json", **headers)
    return r.json()


def add_anomaly_chain(clinic):
    """Crée pour cette clinique la chaîne métier complète que produiront P3, P4 et P2 :
    alerte de rupture (ML) -> exécution de l'agent -> ordre de transfert + reçu blockchain.
    Nécessaire car la base de démo ne contient encore aucune alerte."""
    n = next(_seq)
    med = Medication.objects.order_by("code").first()
    other = Clinic.objects.exclude(pk=clinic.pk).first()
    anomaly = AnomalyAndForecastEvent.objects.create(
        clinic=clinic, medication=med, anomaly_type="STOCKOUT_RISK", severity="CRITICAL",
        z_score=3.4, isolation_forest_score=-0.2, stock_runway_days=2.0)
    execution = AgentLoopExecution.objects.create(
        thread_id=f"t-{n}", trigger_source="GRPC_ANOMALY", anomaly=anomaly,
        final_recommendation="Transfert de 50 boîtes", confidence_score=0.9)
    TransferOrder.objects.create(agent_execution=execution, medication=med,
                                 from_clinic=other, to_clinic=clinic, quantity=50)
    OnChainZKReceipt.objects.create(agent_execution=execution, zk_commitment_hash=f"0x{n:064x}",
                                    tx_hash=f"0x{n + 10**6:064x}", block_number=n + 1)


def add_clinic_with_stocks(i):
    """Ajoute une clinique avec ses 8 stocks et une chaîne d'alerte (pour grossir la base)."""
    clinic = Clinic.objects.create(code=f"TST-{i:03d}", name=f"Clinique test {i}",
                                   governorate="Sfax", clinic_type="CNAM_POLYCLINIC")
    for med in Medication.objects.all():
        MedicationStock.objects.create(clinic=clinic, medication=med, quantity_on_hand=100,
                                       daily_quota_limit=20, avg_daily_dispensation_14d=10.0)
    add_anomaly_chain(clinic)


def count_queries(username="auditeur_sfax"):
    """Exécute la requête imbriquée et compte TOUTES les requêtes SQL envoyées à PostgreSQL."""
    with CaptureQueriesContext(connection) as ctx:
        body = gql(NESTED_QUERY, username=username)
    assert "errors" not in body, body
    return len(ctx.captured_queries), body


# --- Authentification et rôles -------------------------------------------------------
def test_without_token_is_refused():
    body = gql("{ clinics { code } }")
    assert body["data"] is None and "Authentification requise" in body["errors"][0]["message"]


def test_invalid_token_is_refused():
    body = gql("{ clinics { code } }", token="not-a-jwt")
    assert body["data"] is None and body["errors"]


def test_filter_by_governorate():
    body = gql('{ clinics(governorate: "Sfax") { governorate } }', username="pharmacien_tunis")
    assert [c["governorate"] for c in body["data"]["clinics"]] == ["Sfax", "Sfax"]


def test_clinic_by_code_and_runway():
    stock = MedicationStock.objects.select_related("clinic").first()
    stock.quantity_on_hand, stock.avg_daily_dispensation_14d = 20, 10.0
    stock.save()
    q = '{ clinic(code: "%s") { code stocks { runwayDays } } }' % stock.clinic.code
    body = gql(q, username="pharmacien_tunis")
    assert body["data"]["clinic"]["code"] == stock.clinic.code
    assert 2.0 in [s["runwayDays"] for s in body["data"]["clinic"]["stocks"]]


def test_pharmacist_sees_stocks_but_not_audit_data():
    add_anomaly_chain(Clinic.objects.get(code="TUN-CNAM-01"))
    body = gql(NESTED_QUERY, username="pharmacien_tunis")
    clinic = next(c for c in body["data"]["clinics"] if c["code"] == "TUN-CNAM-01")
    assert len(clinic["stocks"]) == 8
    assert clinic["anomalies"] == []  # masquées : même règle que le 403 de REST /anomalies/
    assert "errors" in gql("{ anomalies { severity } }", username="pharmacien_tunis")


def test_auditor_gets_full_nested_chain():
    add_anomaly_chain(Clinic.objects.get(code="TUN-CNAM-01"))
    _, body = count_queries()
    clinic = next(c for c in body["data"]["clinics"] if c["code"] == "TUN-CNAM-01")
    execution = clinic["anomalies"][0]["agentExecutions"][0]
    assert clinic["anomalies"][0]["severity"] == "CRITICAL"
    assert execution["zkReceipt"]["txHash"].startswith("0x")
    assert execution["transferOrder"]["toClinic"]["code"] == "TUN-CNAM-01"


def test_anomalies_feed_filters_severity():
    add_anomaly_chain(Clinic.objects.first())
    body = gql('{ anomalies(severity: "CRITICAL", limit: 5) { severity clinic { code } } }',
               username="admin_national")
    assert body["data"]["anomalies"] and {a["severity"] for a in body["data"]["anomalies"]} == {"CRITICAL"}


def test_patients_are_not_exposed():
    assert "errors" in gql("{ patients { cnamIdHash } }", username="admin_national")


# --- Anti-N+1 (performance) ----------------------------------------------------------
def test_no_n_plus_one_queries_do_not_grow_with_rows():
    """Même requête imbriquée sur 12 puis 42 cliniques (+240 stocks, +30 chaînes d'alertes) :
    le nombre de requêtes SQL doit rester IDENTIQUE. Si quelqu'un casse l'optimiseur un jour,
    ce test échoue avec le message « N+1 detected »."""
    for clinic in Clinic.objects.all()[:3]:
        add_anomaly_chain(clinic)
    small, body_small = count_queries()

    for i in range(30):
        add_clinic_with_stocks(i)
    big, body_big = count_queries()

    assert len(body_big["data"]["clinics"]) == len(body_small["data"]["clinics"]) + 30
    assert big == small, f"N+1 detected: {small} queries -> {big} queries"
    assert small <= 10, f"too many queries for one nested request: {small}"
