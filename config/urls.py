from django.contrib import admin
from django.urls import include, path

from backend.tunisovereign_core.urls import auth_urlpatterns

# REST /api/v1/ (step G2) and GraphQL /graphql/ (step G3) are added next.
urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/", include(auth_urlpatterns)),
]
