"""Tunihara-MedGuard (Track 5) domain models: CNAM chronic-care medication guard."""
import hashlib
import os
import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models import F, Q


class Governorate(models.TextChoices):
    ARIANA = "Ariana", "Ariana"
    BEJA = "Beja", "Béja"
    BEN_AROUS = "Ben_Arous", "Ben Arous"
    BIZERTE = "Bizerte", "Bizerte"
    GABES = "Gabes", "Gabès"
    GAFSA = "Gafsa", "Gafsa"
    JENDOUBA = "Jendouba", "Jendouba"
    KAIROUAN = "Kairouan", "Kairouan"
    KASSERINE = "Kasserine", "Kasserine"
    KEBILI = "Kebili", "Kébili"
    KEF = "Kef", "Le Kef"
    MAHDIA = "Mahdia", "Mahdia"
    MANOUBA = "Manouba", "La Manouba"
    MEDENINE = "Medenine", "Médenine"
    MONASTIR = "Monastir", "Monastir"
    NABEUL = "Nabeul", "Nabeul"
    SFAX = "Sfax", "Sfax"
    SIDI_BOUZID = "Sidi_Bouzid", "Sidi Bouzid"
    SILIANA = "Siliana", "Siliana"
    SOUSSE = "Sousse", "Sousse"
    TATAOUINE = "Tataouine", "Tataouine"
    TOZEUR = "Tozeur", "Tozeur"
    TUNIS = "Tunis", "Tunis"
    ZAGHOUAN = "Zaghouan", "Zaghouan"


class TherapeuticClass(models.TextChoices):
    DIABETES = "DIABETES", "Diabète"
    HYPERTENSION = "HYPERTENSION", "Hypertension"
    CARDIOLOGY = "CARDIOLOGY", "Cardiologie"
    ONCOLOGY = "ONCOLOGY", "Oncologie"
    RESPIRATORY = "RESPIRATORY", "Asthme / BPCO"


class StakeholderUser(AbstractUser):
    class Role(models.TextChoices):
        CLINIC_PHARMACIST = "CLINIC_PHARMACIST", "Pharmacien de clinique"
        REGIONAL_AUDITOR = "REGIONAL_AUDITOR", "Auditeur CNAM régional"
        NATIONAL_ADMIN = "NATIONAL_ADMIN", "Administrateur national (CNAM / Ministère)"
        AGENT_SERVICE = "AGENT_SERVICE", "Compte de service agent IA / MCP"

    role = models.CharField(max_length=24, choices=Role.choices, default=Role.CLINIC_PHARMACIST)
    governorate = models.CharField(max_length=16, choices=Governorate.choices, default=Governorate.TUNIS, db_index=True)
    clinic = models.ForeignKey("Clinic", on_delete=models.SET_NULL, null=True, blank=True, related_name="staff")
    wallet_address = models.CharField(max_length=42, blank=True, null=True)
    preferred_dialect = models.CharField(max_length=16, default="ar-TN")


class Clinic(models.Model):
    class ClinicType(models.TextChoices):
        CNAM_POLYCLINIC = "CNAM_POLYCLINIC", "Polyclinique CNAM"
        REGIONAL_HOSPITAL = "REGIONAL_HOSPITAL", "Hôpital régional"
        BASIC_HEALTH_CENTER = "BASIC_HEALTH_CENTER", "Centre de santé de base"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=120)
    governorate = models.CharField(max_length=16, choices=Governorate.choices, db_index=True)
    clinic_type = models.CharField(max_length=24, choices=ClinicType.choices)
    contract_address = models.CharField(max_length=42, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.code} — {self.name}"


class Medication(models.Model):
    code = models.CharField(max_length=32, unique=True)
    dci_name = models.CharField(max_length=120, help_text="Dénomination commune internationale")
    therapeutic_class = models.CharField(max_length=16, choices=TherapeuticClass.choices, db_index=True)
    unit = models.CharField(max_length=32, default="boîte")
    is_cnam_reimbursed = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.code} — {self.dci_name}"


class MedicationStock(models.Model):
    clinic = models.ForeignKey(Clinic, on_delete=models.CASCADE, related_name="stocks")
    medication = models.ForeignKey(Medication, on_delete=models.CASCADE, related_name="stocks")
    quantity_on_hand = models.PositiveIntegerField(default=0)
    daily_quota_limit = models.PositiveIntegerField(help_text="Quota CNAM max dispensable par jour")
    avg_daily_dispensation_14d = models.FloatField(default=0.0, help_text="Moyenne mobile 14 jours")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["clinic", "medication"], name="unique_stock_per_clinic_medication"),
        ]

    @property
    def runway_days(self) -> float | None:
        """Days of stock left at the 14-day average pace (Table 2: CRITICAL below 5 days)."""
        if self.avg_daily_dispensation_14d <= 0:
            return None
        return round(self.quantity_on_hand / self.avg_daily_dispensation_14d, 1)


class Patient(models.Model):
    """CNAM chronic patient. Only a peppered hash of the CNAM id is stored; the condition never goes on-chain."""

    cnam_id_hash = models.CharField(max_length=64, unique=True)
    governorate = models.CharField(max_length=16, choices=Governorate.choices, db_index=True)
    chronic_condition = models.CharField(max_length=16, choices=TherapeuticClass.choices)
    registered_clinic = models.ForeignKey(Clinic, on_delete=models.PROTECT, related_name="patients")

    @staticmethod
    def hash_cnam_id(raw_cnam_id: str) -> str:
        pepper = os.environ.get("CNAM_ID_PEPPER", "")
        return hashlib.sha256(f"{pepper}{raw_cnam_id}".encode()).hexdigest()


class Prescription(models.Model):
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="prescriptions")
    medication = models.ForeignKey(Medication, on_delete=models.PROTECT, related_name="prescriptions")
    prescriber_clinic = models.ForeignKey(Clinic, on_delete=models.PROTECT, related_name="prescriptions")
    daily_dose_units = models.FloatField()
    issued_at = models.DateField()
    valid_until = models.DateField()

    class Meta:
        indexes = [models.Index(fields=["patient", "medication"])]
        constraints = [
            models.CheckConstraint(condition=Q(valid_until__gte=F("issued_at")), name="prescription_valid_after_issue"),
            models.CheckConstraint(condition=Q(daily_dose_units__gt=0), name="prescription_dose_positive"),
        ]


class DispensationEvent(models.Model):
    """One dispensation reading streamed by a clinic (the Track 5 telemetry)."""

    class Protocol(models.TextChoices):
        GRPC = "gRPC", "gRPC"
        REST = "REST", "REST"
        GRAPHQL = "GraphQL", "GraphQL"

    clinic = models.ForeignKey(Clinic, on_delete=models.CASCADE, related_name="dispensations")
    medication = models.ForeignKey(Medication, on_delete=models.PROTECT, related_name="dispensations")
    prescription = models.ForeignKey(Prescription, on_delete=models.SET_NULL, null=True, blank=True, related_name="dispensations")
    timestamp = models.DateTimeField(db_index=True)
    units_dispensed = models.PositiveIntegerField()
    stock_after = models.PositiveIntegerField()
    ingestion_protocol = models.CharField(max_length=8, choices=Protocol.choices, default=Protocol.GRPC)

    class Meta:
        indexes = [models.Index(fields=["clinic", "medication", "-timestamp"])]
        constraints = [
            models.CheckConstraint(condition=Q(units_dispensed__gt=0), name="dispensation_units_positive"),
        ]


class AnomalyAndForecastEvent(models.Model):
    class AnomalyType(models.TextChoices):
        EPIDEMIC_SURGE = "EPIDEMIC_SURGE", "Pic épidémiologique"
        HOARDING = "HOARDING", "Accaparement"
        DUPLICATE_PRESCRIPTION = "DUPLICATE_PRESCRIPTION", "Double prescription"
        STOCKOUT_RISK = "STOCKOUT_RISK", "Risque de rupture (runway < 5 j)"

    class Severity(models.TextChoices):
        LOW = "LOW", "Normal (≤ 1,8σ)"
        MEDIUM = "MEDIUM", "Surveillance (1,8σ – 3σ)"
        CRITICAL = "CRITICAL", "Critique (> 3σ ou runway < 5 j)"

    clinic = models.ForeignKey(Clinic, on_delete=models.CASCADE, related_name="anomalies")
    medication = models.ForeignKey(Medication, on_delete=models.PROTECT, related_name="anomalies")
    detected_at = models.DateTimeField(auto_now_add=True)
    anomaly_type = models.CharField(max_length=24, choices=AnomalyType.choices)
    severity = models.CharField(max_length=8, choices=Severity.choices)
    z_score = models.FloatField()
    isolation_forest_score = models.FloatField()
    stock_runway_days = models.FloatField(null=True, blank=True)
    forecasted_deficit_24h = models.FloatField(default=0.0)

    class Meta:
        indexes = [models.Index(fields=["severity", "-detected_at"])]


class AgentLoopExecution(models.Model):
    class TriggerSource(models.TextChoices):
        GRPC_ANOMALY = "GRPC_ANOMALY", "Anomalie détectée (gRPC)"
        DARJA_INTENT = "DARJA_INTENT", "Demande pharmacien (Darja)"
        SCHEDULED_AUDIT = "SCHEDULED_AUDIT", "Audit planifié"

    thread_id = models.CharField(max_length=64, db_index=True)
    trigger_source = models.CharField(max_length=16, choices=TriggerSource.choices)
    anomaly = models.ForeignKey(AnomalyAndForecastEvent, on_delete=models.SET_NULL, null=True, blank=True, related_name="agent_executions")
    darja_transcript = models.TextField(blank=True)
    parsed_intent_json = models.JSONField(default=dict)
    mcp_tools_invoked = models.JSONField(default=list)
    skills_executed = models.JSONField(default=list)
    final_recommendation = models.TextField()
    confidence_score = models.FloatField()
    created_at = models.DateTimeField(auto_now_add=True)


class TransferOrder(models.Model):
    class Status(models.TextChoices):
        PROPOSED = "PROPOSED", "Proposé par l'agent"
        APPROVED = "APPROVED", "Approuvé"
        ANCHORED = "ANCHORED", "Ancré on-chain"
        REJECTED = "REJECTED", "Rejeté"

    agent_execution = models.OneToOneField(AgentLoopExecution, on_delete=models.CASCADE, related_name="transfer_order")
    medication = models.ForeignKey(Medication, on_delete=models.PROTECT, related_name="transfer_orders")
    from_clinic = models.ForeignKey(Clinic, on_delete=models.PROTECT, related_name="outgoing_transfers")
    to_clinic = models.ForeignKey(Clinic, on_delete=models.PROTECT, related_name="incoming_transfers")
    quantity = models.PositiveIntegerField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PROPOSED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(from_clinic=F("to_clinic")), name="transfer_between_distinct_clinics"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="transfer_quantity_positive"),
        ]


class OnChainZKReceipt(models.Model):
    agent_execution = models.OneToOneField(AgentLoopExecution, on_delete=models.CASCADE, related_name="zk_receipt")
    zk_commitment_hash = models.CharField(max_length=66, unique=True)
    public_inputs_json = models.JSONField(default=dict)
    tx_hash = models.CharField(max_length=66, unique=True)
    block_number = models.PositiveIntegerField()
    network_name = models.CharField(max_length=32, default="Foundry-Anvil-Local")
    is_verified_on_chain = models.BooleanField(default=False)
