"""JWT authentication (register / login / refresh / me) and the role-based permission classes."""
import re

from django.contrib.auth.password_validation import validate_password
from rest_framework import generics, permissions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView

from .models import StakeholderUser

Role = StakeholderUser.Role


# --- JWT with custom claims -------------------------------------------------
class MedGuardTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Embeds role, governorate, clinic and wallet in the token so services can authorise without a DB hit."""

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token["role"] = user.role
        token["governorate"] = user.governorate
        token["clinic_code"] = user.clinic.code if user.clinic else ""
        token["wallet_address"] = user.wallet_address or ""
        return token


class MedGuardTokenObtainPairView(TokenObtainPairView):
    serializer_class = MedGuardTokenObtainPairSerializer


# --- Registration -------------------------------------------------------------
class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True)

    class Meta:
        model = StakeholderUser
        fields = ("id", "username", "email", "password", "governorate", "clinic", "wallet_address", "role")
        read_only_fields = ("id", "role")  # public sign-up can never pick a privileged role

    def validate_password(self, value):
        validate_password(value)
        return value

    def validate_wallet_address(self, value):
        if value and not re.fullmatch(r"0x[0-9a-fA-F]{40}", value):
            raise serializers.ValidationError("Adresse EVM invalide (0x suivi de 40 caractères hexadécimaux).")
        return value

    def create(self, validated_data):
        password = validated_data.pop("password")
        user = StakeholderUser(role=Role.CLINIC_PHARMACIST, **validated_data)
        user.set_password(password)
        user.save()
        return user


class RegisterView(generics.CreateAPIView):
    """POST /api/auth/register/ — creates a CLINIC_PHARMACIST; other roles are granted by a national admin."""

    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]
    authentication_classes = []


class MeView(APIView):
    """GET /api/auth/me/ — who am I (401 without a valid token)."""

    def get(self, request):
        u = request.user
        return Response({"username": u.username, "role": u.role, "governorate": u.governorate,
                         "clinic_code": u.clinic.code if u.clinic else None})


# --- Role-based permissions ---------------------------------------------------
class _HasRole(permissions.BasePermission):
    allowed_roles: tuple = ()

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.role in self.allowed_roles)


class IsClinicPharmacist(_HasRole):
    """Dispensation and stock endpoints of a clinic."""
    allowed_roles = (Role.CLINIC_PHARMACIST, Role.NATIONAL_ADMIN)


class IsRegionalAuditor(_HasRole):
    """Anomalies, agent traces and on-chain receipts (the agent service reads them too)."""
    allowed_roles = (Role.REGIONAL_AUDITOR, Role.NATIONAL_ADMIN, Role.AGENT_SERVICE)


class IsNationalAdmin(_HasRole):
    """Quota policy changes and transfer approvals."""
    allowed_roles = (Role.NATIONAL_ADMIN,)
