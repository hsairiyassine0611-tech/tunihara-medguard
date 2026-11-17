from django.urls import path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView

from . import api_rest
from .security import MeView, MedGuardTokenObtainPairView, RegisterView

auth_urlpatterns = [
    path("register/", RegisterView.as_view(), name="auth-register"),
    path("login/", MedGuardTokenObtainPairView.as_view(), name="auth-login"),
    path("refresh/", TokenRefreshView.as_view(), name="auth-refresh"),
    path("me/", MeView.as_view(), name="auth-me"),
]

router = DefaultRouter()
router.register("clinics", api_rest.ClinicViewSet)
router.register("medications", api_rest.MedicationViewSet)
router.register("stocks", api_rest.MedicationStockViewSet)
router.register("dispensations", api_rest.DispensationEventViewSet)
router.register("anomalies", api_rest.AnomalyViewSet)
router.register("agent-executions", api_rest.AgentLoopExecutionViewSet)
router.register("transfer-orders", api_rest.TransferOrderViewSet)
router.register("zk-receipts", api_rest.OnChainZKReceiptViewSet)

api_v1_urlpatterns = router.urls + [
    path("darja-intent/", api_rest.darja_intent, name="darja-intent"),
]
