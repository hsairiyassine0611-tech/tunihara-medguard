"""Application Celery du projet : l'« ouvrier » d'arrière-plan et son « horloge » — T02.

À QUOI SERT CE FICHIER (côté métier)
    Certains travaux sont longs ou périodiques : contrôle horaire des stocks critiques,
    et bientôt le calcul ML (P3) ou l'exécution de l'agent IA (P4). On ne veut pas faire
    attendre l'utilisateur de l'API pendant ce temps : Celery les exécute en arrière-plan.

COMMENT ÇA MARCHE
    - Redis sert de file d'attente (« broker ») entre Django et l'ouvrier.
    - celery-worker récupère les tâches dans Redis et les exécute.
    - celery-beat dépose les tâches périodiques dans Redis à l'heure prévue.

LIAISONS AVEC LES AUTRES FICHIERS
    - config/__init__.py : charge cette application au démarrage de Django.
    - settings.py        : tous les réglages commençant par CELERY_ (broker, fuseau, planning).
    - tasks.py           : les tâches, trouvées automatiquement par autodiscover_tasks().
    - docker-compose.yml : les commandes « celery -A config worker » et « celery -A config beat ».
"""
import os

from celery import Celery

# Celery a besoin des réglages Django (base de données, Redis…).
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("medguard")
# Lit dans settings.py tous les réglages qui commencent par « CELERY_ ».
app.config_from_object("django.conf:settings", namespace="CELERY")
# Cherche automatiquement les fichiers tasks.py des applications (backend/tunisovereign_core/tasks.py).
app.autodiscover_tasks()
