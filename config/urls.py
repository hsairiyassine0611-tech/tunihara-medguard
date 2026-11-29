from django.contrib import admin
from django.urls import include, path

# Routes HTTP « classiques » du projet. (/events/, le temps réel, est routé à part dans asgi.py.)
#   admin/    : interface d'administration Django
#   api/auth/ : JWT (register, login, refresh, me)  -> security.py
#   api/v1/   : API REST des ressources CNAM          -> api_rest.py
#   graphql/  : API GraphQL imbriquée (T01)           -> graphql_view.py + schema_graphql.py
from backend.tunisovereign_core.graphql_view import JWTGraphQLView
from backend.tunisovereign_core.schema_graphql import schema
from backend.tunisovereign_core.urls import api_v1_urlpatterns, auth_urlpatterns

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/", include(auth_urlpatterns)),
    path("api/v1/", include(api_v1_urlpatterns)),
    path("graphql/", JWTGraphQLView.as_view(schema=schema)),
]
