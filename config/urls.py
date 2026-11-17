from django.contrib import admin
from django.urls import include, path

from backend.tunisovereign_core.urls import api_v1_urlpatterns, auth_urlpatterns

# GraphQL /graphql/ is added in step G3.
urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/", include(auth_urlpatterns)),
    path("api/v1/", include(api_v1_urlpatterns)),
]
