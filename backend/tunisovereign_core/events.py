"""Temps réel de Tunihara-MedGuard : signaux post_save -> Redis -> flux SSE sur /events/ — T02.

À QUOI SERT CE FICHIER (côté métier)
    Quand un médicament chronique risque la rupture, chaque minute compte. Dès qu'une
    nouvelle alerte ML, une décision de l'agent IA ou une preuve blockchain est enregistrée,
    le dashboard doit le savoir IMMÉDIATEMENT, sans redemander toutes les secondes
    « y a-t-il du nouveau ? ». Ce fichier pousse donc une notification en direct
    (Server-Sent Events) à chaque dashboard connecté.

LE TRAJET D'UNE NOTIFICATION
    1. Le ML (P3), l'agent (P4) ou la blockchain (P2) enregistre une ligne en base.
    2. Le signal post_save de Django le détecte (_on_created), après le COMMIT.
    3. publish_event() dépose le message dans Redis, groupe « medguard_events ».
    4. Chaque connexion /events/ ouverte (EventStreamConsumer) le reçoit et l'écrit :
           event: anomaly
           data: {"type": "anomaly", "id": 3}

CONTRAT DE L'ÉQUIPE (docs/PLAN.md §3) — à ne pas modifier sans prévenir l'équipe
    Chaque événement vaut {"type": "anomaly" | "agent" | "receipt", "id": <clé primaire>}.

SÉCURITÉ (à savoir expliquer à l'oral)
    Un événement ne contient QU'un type et un numéro, jamais de donnée médicale ou métier.
    Le dashboard lit ensuite le détail via GraphQL/REST, protégés par JWT.
    C'est pourquoi /events/ ne demande pas de token.

LIAISONS AVEC LES AUTRES FICHIERS
    - models.py          : les 3 tables surveillées (alertes, exécutions d'agent, reçus).
    - apps.py            : appelle connect_signals() au démarrage de Django.
    - config/asgi.py     : envoie l'adresse /events/ vers EventStreamConsumer.
    - settings.py        : CHANNEL_LAYERS = Redis, la « boîte aux lettres » partagée.
    - schema_graphql.py  : là où le dashboard lit le détail de l'objet annoncé (T01).
    - tests/test_events.py : vérifie signaux, format du flux, ping et robustesse.
"""
import asyncio
import json
import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.db.models.signals import post_save

from .models import AgentLoopExecution, AnomalyAndForecastEvent, OnChainZKReceipt

logger = logging.getLogger(__name__)

# Nom du groupe Redis : tous les dashboards connectés y sont inscrits.
GROUP = "medguard_events"

# Les 3 tables surveillées et le « type » envoyé pour chacune (contrat de l'équipe).
EVENT_TYPES = {
    AnomalyAndForecastEvent: "anomaly",  # nouvelle alerte du détecteur ML (P3)
    AgentLoopExecution: "agent",          # nouvelle décision de l'agent LangGraph (P4)
    OnChainZKReceipt: "receipt",          # nouvelle preuve de transfert sur la blockchain (P2)
}


# =================================================================================
# CÔTÉ ÉMETTEUR (code Django classique, synchrone)
# =================================================================================
def publish_event(event_type: str, obj_id) -> None:
    """Envoie un événement à tous les dashboards connectés, via Redis.

    Ne fait JAMAIS échouer l'enregistrement en base : si Redis est en panne, l'alerte
    est quand même sauvegardée, seule la notification en direct est perdue.
    """
    layer = get_channel_layer()  # la couche Redis définie dans settings.CHANNEL_LAYERS
    if layer is None:
        return
    try:
        # Redis fonctionne en asynchrone, Django en synchrone : async_to_sync fait le pont.
        # "type": "medguard.event" est le nom interne du message dans Channels.
        async_to_sync(layer.group_send)(GROUP, {"type": "medguard.event", "event_type": event_type, "id": obj_id})
    except Exception:
        logger.warning("SSE publish failed for %s %s", event_type, obj_id, exc_info=True)


def _on_created(sender, instance, created, **kwargs):
    """Le « gardien » : appelé par Django après chaque sauvegarde d'une des 3 tables."""
    if created:  # seulement une NOUVELLE ligne, pas une simple modification
        # on_commit : on attend que la ligne soit réellement enregistrée dans PostgreSQL.
        # Ainsi on n'annonce jamais une alerte qui serait annulée (rollback), et le
        # dashboard peut la lire tout de suite via GraphQL.
        transaction.on_commit(lambda: publish_event(EVENT_TYPES[sender], instance.pk))


def connect_signals() -> None:
    """Branche le gardien sur les 3 tables. Appelée une seule fois par apps.py (ready())."""
    for model in EVENT_TYPES:
        # dispatch_uid : évite de brancher deux fois le même gardien.
        post_save.connect(_on_created, sender=model, dispatch_uid=f"sse-{model.__name__}")


# =================================================================================
# CÔTÉ RÉCEPTEUR (asynchrone : une instance par connexion /events/ ouverte)
# =================================================================================
async def _wait_for_disconnect(receive):
    """Se termine quand le navigateur ou le dashboard ferme la connexion."""
    while (await receive())["type"] != "http.disconnect":
        pass


class EventStreamConsumer:
    """GET /events/ -> flux « text/event-stream » qui reste ouvert et reçoit chaque événement.

    Pourquoi une petite application ASGI écrite à la main, et non AsyncHttpConsumer de
    Channels ? Parce qu'AsyncHttpConsumer ferme la réponse dès que sa méthode handle()
    se termine : le flux ne restait jamais ouvert (bug révélé par les tests).

    Ici on boucle jusqu'à la déconnexion, en attendant DEUX choses en même temps :
      - un nouveau message dans notre boîte Redis -> on l'envoie au dashboard ;
      - la fermeture par le client                -> on sort proprement.
    Si rien n'arrive pendant HEARTBEAT_SECONDS, on envoie « : ping » pour garder la
    connexion vivante (un commentaire SSE, ignoré par les clients).
    """

    HEARTBEAT_SECONDS = 15

    @classmethod
    def as_asgi(cls):
        """Même usage que les consumers Channels dans config/asgi.py."""
        return cls()

    async def __call__(self, scope, receive, send):
        layer = get_channel_layer()
        channel = await layer.new_channel()  # boîte aux lettres privée de CE dashboard
        await layer.group_add(GROUP, channel)  # inscription au groupe : il recevra tout
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"Content-Type", b"text/event-stream"),  # dit au client : « ceci est un flux SSE »
            (b"Cache-Control", b"no-cache"),
            (b"X-Accel-Buffering", b"no"),  # pas de mise en tampon par un proxy : envoi immédiat
        ]})
        # Premier message : confirme au client qu'il est bien connecté.
        await send({"type": "http.response.body", "body": b": connected\n\n", "more_body": True})

        disconnected = asyncio.ensure_future(_wait_for_disconnect(receive))
        next_message = asyncio.ensure_future(layer.receive(channel))
        try:
            while True:
                # On attend le premier des deux : un message Redis ou la déconnexion.
                done, _ = await asyncio.wait({disconnected, next_message}, timeout=self.HEARTBEAT_SECONDS,
                                             return_when=asyncio.FIRST_COMPLETED)
                if disconnected in done:
                    break  # le dashboard est parti
                if next_message in done:
                    try:
                        message = next_message.result()
                    except Exception:
                        # Petit souci Redis : on garde le flux ouvert et on se remet à écouter
                        # (bug réel rencontré avec redis-py 8, voir settings.CHANNEL_LAYERS).
                        logger.warning("SSE receive failed, retrying", exc_info=True)
                        next_message = asyncio.ensure_future(layer.receive(channel))
                        continue
                    # Format SSE : une ligne « event: », une ligne « data: », puis une ligne vide.
                    payload = json.dumps({"type": message["event_type"], "id": message["id"]})
                    chunk = f"event: {message['event_type']}\ndata: {payload}\n\n"
                    next_message = asyncio.ensure_future(layer.receive(channel))
                else:
                    chunk = ": ping\n\n"  # 15 s sans événement : « je suis toujours là »
                await send({"type": "http.response.body", "body": chunk.encode(), "more_body": True})
        finally:
            # Nettoyage : on arrête d'écouter et on se désinscrit du groupe Redis.
            next_message.cancel()
            disconnected.cancel()
            await layer.group_discard(GROUP, channel)
