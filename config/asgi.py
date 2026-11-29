"""Point d'entrée ASGI du serveur : l'« aiguilleur » des requêtes HTTP (T02).

À QUOI SERT CE FICHIER
    Daphne (le serveur lancé par « runserver ») appelle « application » pour chaque requête.
    L'aiguilleur regarde l'adresse demandée :
      - /events/      -> flux temps réel SSE, connexion qui RESTE OUVERTE (events.py) ;
      - tout le reste -> Django classique : /api/ (REST), /graphql/ (T01), /admin/…
                         requête -> réponse -> connexion fermée.
    Django classique ne sait pas garder une connexion ouverte : c'est pour cela que
    /events/ passe par Channels.

LIAISONS AVEC LES AUTRES FICHIERS
    - events.py      : EventStreamConsumer, qui gère /events/.
    - config/urls.py : les routes de Django classique (REST, GraphQL, admin).
    - settings.py    : ASGI_APPLICATION pointe vers ce fichier ; « daphne » dans INSTALLED_APPS.
"""
import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Django doit être initialisé AVANT d'importer du code qui utilise les modèles (events.py).
django_asgi_app = get_asgi_application()

from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from django.urls import path, re_path  # noqa: E402

from backend.tunisovereign_core.events import EventStreamConsumer  # noqa: E402

application = ProtocolTypeRouter({
    "http": URLRouter([
        path("events/", EventStreamConsumer.as_asgi()),  # temps réel (T02)
        re_path(r"", django_asgi_app),                   # tout le reste : Django normal
    ]),
})
