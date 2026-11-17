from django.contrib import admin
from django.urls import path

# REST (/api/), GraphQL (/graphql/) and JWT routes are added in Week 1 step G.
urlpatterns = [
    path("admin/", admin.site.urls),
]
