"""
REST API (Django REST Framework), mounted under /api/v1/. JWT routes live in security.py (/api/auth/).

  clinics/  medications/  stocks/     read: any authenticated user · write: national admin
  dispensations/                      read: pharmacist, auditor · create: pharmacist (decrements stock)
  anomalies/  agent-executions/  zk-receipts/   read-only: auditor, admin, agent service
  transfer-orders/                    read: auditor · POST {id}/approve/: national admin
  darja-intent/                       POST: pharmacist — queues an agent run (202 Accepted)
"""
import uuid

from django.db import transaction
from django.db.models import F
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response

from .models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    Clinic,
    DispensationEvent,
    Medication,
    MedicationStock,
    OnChainZKReceipt,
    StakeholderUser,
    TransferOrder,
)
from .security import IsClinicPharmacist, IsNationalAdmin, IsRegionalAuditor

Role = StakeholderUser.Role


def _any(*perms):
    """Allow the request if any of the given permission classes allows it."""
    class AnyOf(permissions.BasePermission):
        def has_permission(self, request, view):
            return any(p().has_permission(request, view) for p in perms)
    return AnyOf


class ReadAuthenticatedWriteAdmin(viewsets.ModelViewSet):
    """Reference data: everyone logged in can read, only a national admin can change it."""

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        return [IsNationalAdmin()]


# --- Serializers ----------------------------------------------------------------
class ClinicSerializer(serializers.ModelSerializer):
    class Meta:
        model = Clinic
        fields = "__all__"


class MedicationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Medication
        fields = "__all__"


class MedicationStockSerializer(serializers.ModelSerializer):
    runway_days = serializers.FloatField(read_only=True)
    clinic_code = serializers.CharField(source="clinic.code", read_only=True)
    medication_code = serializers.CharField(source="medication.code", read_only=True)

    class Meta:
        model = MedicationStock
        fields = "__all__"


class DispensationEventSerializer(serializers.ModelSerializer):
    clinic = serializers.PrimaryKeyRelatedField(queryset=Clinic.objects.all(), required=False)

    class Meta:
        model = DispensationEvent
        fields = "__all__"
        read_only_fields = ("stock_after", "ingestion_protocol")

    def validate(self, attrs):
        user = self.context["request"].user
        if user.role == Role.CLINIC_PHARMACIST:
            if not user.clinic:
                raise serializers.ValidationError("Ce pharmacien n'est rattaché à aucune clinique.")
            if attrs.get("clinic", user.clinic) != user.clinic:
                raise serializers.ValidationError({"clinic": "Un pharmacien ne dispense que dans sa clinique."})
            attrs["clinic"] = user.clinic
        elif "clinic" not in attrs:
            raise serializers.ValidationError({"clinic": "Champ obligatoire."})
        prescription = attrs.get("prescription")
        if prescription and prescription.medication_id != attrs["medication"].id:
            raise serializers.ValidationError({"prescription": "Le médicament ne correspond pas à l'ordonnance."})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        stock = (MedicationStock.objects.select_for_update()
                 .filter(clinic=validated_data["clinic"], medication=validated_data["medication"]).first())
        if stock is None:
            raise serializers.ValidationError({"medication": "Ce médicament n'est pas stocké dans cette clinique."})
        if validated_data["units_dispensed"] > stock.quantity_on_hand:
            raise serializers.ValidationError(
                {"units_dispensed": f"Stock insuffisant ({stock.quantity_on_hand} disponibles)."})
        stock.quantity_on_hand -= validated_data["units_dispensed"]
        stock.save(update_fields=["quantity_on_hand", "updated_at"])
        return DispensationEvent.objects.create(
            **validated_data, stock_after=stock.quantity_on_hand,
            ingestion_protocol=DispensationEvent.Protocol.REST,
        )


class AnomalySerializer(serializers.ModelSerializer):
    class Meta:
        model = AnomalyAndForecastEvent
        fields = "__all__"


class OnChainZKReceiptSerializer(serializers.ModelSerializer):
    class Meta:
        model = OnChainZKReceipt
        fields = "__all__"


class TransferOrderSerializer(serializers.ModelSerializer):
    class Meta:
        model = TransferOrder
        fields = "__all__"


class AgentLoopExecutionSerializer(serializers.ModelSerializer):
    zk_receipt = OnChainZKReceiptSerializer(read_only=True)
    transfer_order = TransferOrderSerializer(read_only=True)

    class Meta:
        model = AgentLoopExecution
        fields = "__all__"


class DarjaIntentSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=2000)
    medication = serializers.PrimaryKeyRelatedField(queryset=Medication.objects.all(), required=False)


# --- ViewSets ---------------------------------------------------------------------
class ClinicViewSet(ReadAuthenticatedWriteAdmin):
    queryset = Clinic.objects.all().order_by("code")
    serializer_class = ClinicSerializer
    filterset_fields = ["governorate", "clinic_type"]


class MedicationViewSet(ReadAuthenticatedWriteAdmin):
    queryset = Medication.objects.all().order_by("code")
    serializer_class = MedicationSerializer
    filterset_fields = ["therapeutic_class", "is_cnam_reimbursed"]


class MedicationStockViewSet(ReadAuthenticatedWriteAdmin):
    queryset = MedicationStock.objects.select_related("clinic", "medication").order_by("clinic__code", "medication__code")
    serializer_class = MedicationStockSerializer
    filterset_fields = {"clinic": ["exact"], "clinic__governorate": ["exact"],
                        "medication__therapeutic_class": ["exact"]}

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("critical") == "true":  # runway < 5 days (Table 2)
            qs = qs.filter(avg_daily_dispensation_14d__gt=0, quantity_on_hand__lt=5 * F("avg_daily_dispensation_14d"))
        return qs


class DispensationEventViewSet(viewsets.ModelViewSet):
    queryset = DispensationEvent.objects.select_related("clinic", "medication").order_by("-timestamp")
    serializer_class = DispensationEventSerializer
    http_method_names = ["get", "post", "head", "options"]  # dispensations are an append-only log
    filterset_fields = {"clinic": ["exact"], "clinic__governorate": ["exact"], "medication": ["exact"],
                        "medication__therapeutic_class": ["exact"], "ingestion_protocol": ["exact"],
                        "timestamp": ["gte", "lte"]}
    ordering_fields = ["timestamp", "units_dispensed"]

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsClinicPharmacist()]
        return [_any(IsClinicPharmacist, IsRegionalAuditor)()]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.role == Role.CLINIC_PHARMACIST:
            qs = qs.filter(clinic=user.clinic)
        return qs


class AnomalyViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AnomalyAndForecastEvent.objects.select_related("clinic", "medication").order_by("-detected_at")
    serializer_class = AnomalySerializer
    permission_classes = [IsRegionalAuditor]
    filterset_fields = {"severity": ["exact"], "anomaly_type": ["exact"], "clinic": ["exact"],
                        "clinic__governorate": ["exact"], "detected_at": ["gte", "lte"]}


class AgentLoopExecutionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = (AgentLoopExecution.objects.select_related("zk_receipt", "transfer_order")
                .order_by("-created_at"))
    serializer_class = AgentLoopExecutionSerializer
    permission_classes = [IsRegionalAuditor]
    filterset_fields = ["trigger_source", "thread_id"]


class TransferOrderViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TransferOrder.objects.select_related("from_clinic", "to_clinic", "medication").order_by("-created_at")
    serializer_class = TransferOrderSerializer
    permission_classes = [IsRegionalAuditor]
    filterset_fields = ["status", "from_clinic", "to_clinic", "medication"]

    @action(detail=True, methods=["post"], permission_classes=[IsNationalAdmin])
    def approve(self, request, pk=None):
        """POST /api/v1/transfer-orders/{id}/approve/ — the national admin validates: the agent resumes and anchors."""
        return self._decide(request, approved=True)

    @action(detail=True, methods=["post"], permission_classes=[IsNationalAdmin])
    def reject(self, request, pk=None):
        """POST /api/v1/transfer-orders/{id}/reject/ — the national admin refuses: nothing goes on-chain."""
        return self._decide(request, approved=False)

    def _decide(self, request, approved: bool):
        from agent.graph import resume_agent  # lazy: the agent stack is heavy
        order = self.get_object()
        retry = approved and order.status == TransferOrder.Status.APPROVED  # anchoring failed last time
        if order.status != TransferOrder.Status.PROPOSED and not retry:
            return Response({"detail": f"Ordre déjà {order.get_status_display().lower()}."},
                            status=status.HTTP_409_CONFLICT)
        try:
            resume_agent(order.agent_execution.thread_id, approved, request.user.username)
        except LookupError:  # order not paused in an agent run (created by hand): plain status change
            if order.status != TransferOrder.Status.PROPOSED:
                return Response({"detail": f"Ordre déjà {order.get_status_display().lower()}."},
                                status=status.HTTP_409_CONFLICT)
            order.status = TransferOrder.Status.APPROVED if approved else TransferOrder.Status.REJECTED
            order.save(update_fields=["status"])
        except Exception as exc:  # chain or LLM down: decision kept, anchoring can be retried with approve
            return Response({"detail": f"Ancrage impossible pour l'instant ({type(exc).__name__}) : "
                                       "relancer l'approbation quand la blockchain est disponible."},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        order.refresh_from_db()
        return Response(TransferOrderSerializer(order).data)


class OnChainZKReceiptViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = OnChainZKReceipt.objects.select_related("agent_execution").order_by("-block_number")
    serializer_class = OnChainZKReceiptSerializer
    permission_classes = [IsRegionalAuditor]
    filterset_fields = ["network_name", "is_verified_on_chain"]


@api_view(["POST"])
@permission_classes([IsClinicPharmacist])
def darja_intent(request):
    """POST /api/v1/darja-intent/ — a pharmacist reports a need in Darja/French text.

    Records the request, runs the LangGraph agent on it and returns the outcome (status, recommendation,
    transfer order if any).
    shortcut: the agent runs inside the request (a few seconds with Groq); move it to Celery if it gets slow.
    """
    from agent.graph import run_agent  # lazy: the agent stack is heavy and only this view needs it

    data = DarjaIntentSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    medication = data.validated_data.get("medication")
    execution = AgentLoopExecution.objects.create(
        thread_id=f"darja-{uuid.uuid4().hex[:12]}",
        trigger_source=AgentLoopExecution.TriggerSource.DARJA_INTENT,
        darja_transcript=data.validated_data["text"],
        parsed_intent_json={"clinic_code": request.user.clinic.code if request.user.clinic else None,
                            "medication_code": medication.code if medication else None},
        final_recommendation="",
        confidence_score=0.0,
    )
    try:
        execution = run_agent(AgentLoopExecution.TriggerSource.DARJA_INTENT, execution_id=execution.id)
    except Exception as exc:  # MCP, chain or database unreachable: a clear 503 instead of a 500
        return Response({"thread_id": execution.thread_id, "status": "AGENT_UNAVAILABLE",
                         "detail": f"L'agent n'a pas pu terminer ({type(exc).__name__})."},
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)
    order = TransferOrder.objects.filter(agent_execution=execution).first()
    return Response({"thread_id": execution.thread_id, "status": execution.parsed_intent_json.get("status"),
                     "recommendation": execution.final_recommendation,
                     "transfer_order": TransferOrderSerializer(order).data if order else None})
