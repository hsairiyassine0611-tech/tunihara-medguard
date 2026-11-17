from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView

from .security import MeView, MedGuardTokenObtainPairView, RegisterView

auth_urlpatterns = [
    path("register/", RegisterView.as_view(), name="auth-register"),
    path("login/", MedGuardTokenObtainPairView.as_view(), name="auth-login"),
    path("refresh/", TokenRefreshView.as_view(), name="auth-refresh"),
    path("me/", MeView.as_view(), name="auth-me"),
]
