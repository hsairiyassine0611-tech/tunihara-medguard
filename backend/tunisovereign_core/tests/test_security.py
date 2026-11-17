import pytest
from rest_framework.test import APIClient, APIRequestFactory
from rest_framework_simplejwt.tokens import AccessToken

from backend.tunisovereign_core.models import StakeholderUser
from backend.tunisovereign_core.security import IsClinicPharmacist, IsNationalAdmin, IsRegionalAuditor

pytestmark = pytest.mark.django_db
Role = StakeholderUser.Role
PASSWORD = "Tunihara-Test-2026!"


@pytest.fixture
def client():
    return APIClient()


def make_user(username, role):
    return StakeholderUser.objects.create_user(username=username, password=PASSWORD, role=role, governorate="Sfax")


def test_register_always_creates_a_pharmacist(client):
    r = client.post("/api/auth/register/", {"username": "hacker", "password": PASSWORD,
                                            "governorate": "Tunis", "role": "NATIONAL_ADMIN"}, format="json")
    assert r.status_code == 201
    assert StakeholderUser.objects.get(username="hacker").role == Role.CLINIC_PHARMACIST


def test_register_rejects_weak_password_and_bad_wallet(client):
    r = client.post("/api/auth/register/", {"username": "weak", "password": "123",
                                            "wallet_address": "0x123"}, format="json")
    assert r.status_code == 400
    assert {"password", "wallet_address"} <= r.json().keys()


def test_login_token_carries_role_claims_and_refresh_works(client):
    make_user("auditeur", Role.REGIONAL_AUDITOR)
    r = client.post("/api/auth/login/", {"username": "auditeur", "password": PASSWORD}, format="json")
    assert r.status_code == 200
    claims = AccessToken(r.json()["access"])
    assert claims["role"] == "REGIONAL_AUDITOR" and claims["governorate"] == "Sfax"
    r2 = client.post("/api/auth/refresh/", {"refresh": r.json()["refresh"]}, format="json")
    assert r2.status_code == 200 and "access" in r2.json()


def test_wrong_password_is_401(client):
    make_user("auditeur", Role.REGIONAL_AUDITOR)
    r = client.post("/api/auth/login/", {"username": "auditeur", "password": "wrong"}, format="json")
    assert r.status_code == 401


def test_me_requires_a_token(client):
    assert client.get("/api/auth/me/").status_code == 401
    user = make_user("pharma", Role.CLINIC_PHARMACIST)
    client.force_authenticate(user)
    assert client.get("/api/auth/me/").json()["role"] == "CLINIC_PHARMACIST"


@pytest.mark.parametrize("permission, allowed", [
    (IsClinicPharmacist, {Role.CLINIC_PHARMACIST, Role.NATIONAL_ADMIN}),
    (IsRegionalAuditor, {Role.REGIONAL_AUDITOR, Role.NATIONAL_ADMIN, Role.AGENT_SERVICE}),
    (IsNationalAdmin, {Role.NATIONAL_ADMIN}),
])
def test_role_permissions_matrix(permission, allowed):
    request = APIRequestFactory().get("/")
    for role in Role.values:
        request.user = StakeholderUser(username=role, role=role)
        assert permission().has_permission(request, None) == (role in allowed), role
