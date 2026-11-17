from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    CooperativeUnit,
    OnChainZKReceipt,
    ResourceNodePlot,
    StakeholderUser,
    TelemetryReading,
)


@admin.register(StakeholderUser)
class StakeholderUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (
        ("Tunihara-MedGuard", {"fields": ("role", "governorate", "wallet_address", "preferred_dialect")}),
    )
    list_display = ("username", "role", "governorate", "is_staff")
    list_filter = ("role", "governorate")


# Template (Track 1) models; replaced by the Track 5 models in Week 1 step F.
admin.site.register([CooperativeUnit, ResourceNodePlot, TelemetryReading,
                     AnomalyAndForecastEvent, AgentLoopExecution, OnChainZKReceipt])
