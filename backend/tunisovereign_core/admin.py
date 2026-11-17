from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    Clinic,
    DispensationEvent,
    Medication,
    MedicationStock,
    OnChainZKReceipt,
    Patient,
    Prescription,
    StakeholderUser,
    TransferOrder,
)


@admin.register(StakeholderUser)
class StakeholderUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (
        ("Tunihara-MedGuard", {"fields": ("role", "governorate", "clinic", "wallet_address", "preferred_dialect")}),
    )
    list_display = ("username", "role", "governorate", "clinic", "is_staff")
    list_filter = ("role", "governorate")


@admin.register(Clinic)
class ClinicAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "governorate", "clinic_type")
    list_filter = ("governorate", "clinic_type")
    search_fields = ("code", "name")


@admin.register(Medication)
class MedicationAdmin(admin.ModelAdmin):
    list_display = ("code", "dci_name", "therapeutic_class", "is_cnam_reimbursed")
    list_filter = ("therapeutic_class",)


@admin.register(MedicationStock)
class MedicationStockAdmin(admin.ModelAdmin):
    list_display = ("clinic", "medication", "quantity_on_hand", "daily_quota_limit", "runway_days")
    list_filter = ("clinic__governorate", "medication__therapeutic_class")


@admin.register(DispensationEvent)
class DispensationEventAdmin(admin.ModelAdmin):
    list_display = ("timestamp", "clinic", "medication", "units_dispensed", "stock_after", "ingestion_protocol")
    list_filter = ("ingestion_protocol", "clinic__governorate")


@admin.register(AnomalyAndForecastEvent)
class AnomalyAdmin(admin.ModelAdmin):
    list_display = ("detected_at", "clinic", "medication", "anomaly_type", "severity", "z_score")
    list_filter = ("severity", "anomaly_type")


admin.site.register([Patient, Prescription, AgentLoopExecution, TransferOrder, OnChainZKReceipt])
