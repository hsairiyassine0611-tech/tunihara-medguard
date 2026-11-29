"""Vue HTTP de l'adresse /graphql/, authentifiée par le même token JWT que le REST — T01.

À QUOI SERT CE FICHIER (côté métier)
    C'est le « garde à l'entrée » de GraphQL. Les données des cliniques CNAM ne doivent
    être lues que par des utilisateurs identifiés (pharmacien, auditeur, admin, agent IA).
    Cette vue lit le token JWT reçu après POST /api/auth/login/ et identifie l'utilisateur ;
    le schéma décide ensuite, selon son rôle, ce qu'il a le droit de voir.

LIAISONS AVEC LES AUTRES FICHIERS
    - config/urls.py     : branche cette vue sur /graphql/ avec le schéma.
    - schema_graphql.py  : ses permissions lisent request.user posé ici.
    - security.py        : génère les tokens JWT (login) que cette vue vérifie.
    - settings.py        : SIMPLE_JWT (durée de validité des tokens).
"""
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from strawberry.django.views import GraphQLView


# csrf_exempt : la protection CSRF vise les cookies de session du navigateur. Ici
# l'identité vient d'un token dans l'en-tête Authorization, donc le CSRF ne s'applique pas.
@method_decorator(csrf_exempt, name="dispatch")
class JWTGraphQLView(GraphQLView):
    """Lit « Authorization: Bearer <token> » avant de passer la requête à GraphQL.

    - Token valide          -> request.user = l'utilisateur (avec son rôle, sa clinique…).
    - Pas de token ou faux  -> request.user reste anonyme ; le schéma refusera la lecture
                               avec le message « Authentification requise ».
    La page GraphiQL (ouverte dans un navigateur) reste accessible pour explorer l'API.
    """

    def dispatch(self, request, *args, **kwargs):
        # dispatch() est appelée par Django pour CHAQUE requête, avant tout le reste.
        try:
            # Même classe que le REST (settings.REST_FRAMEWORK) : on ne réinvente pas l'auth.
            result = JWTAuthentication().authenticate(request)
        except AuthenticationFailed:
            # Token expiré ou falsifié : on ne plante pas, l'utilisateur reste anonyme.
            result = None
        if result is not None:
            request.user = result[0]  # (utilisateur, token) -> on garde l'utilisateur
        return super().dispatch(request, *args, **kwargs)
