import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Plain HTTP for now; Channels ProtocolTypeRouter (SSE/WebSockets) is added in Week 2.
application = get_asgi_application()
