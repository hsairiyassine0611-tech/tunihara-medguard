"""Paquet de configuration Django (T02 : ajout du chargement de Celery).

Python lit ce fichier en premier quand Django démarre. En y important l'application
Celery, on garantit qu'elle est toujours chargée avec Django, et que les tâches
déclarées avec @shared_task (tasks.py) s'y rattachent.

Liaisons : config/celery.py (l'application chargée ici), tasks.py (les tâches).
"""
from .celery import app as celery_app

__all__ = ("celery_app",)
