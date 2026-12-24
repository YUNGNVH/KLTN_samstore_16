import os
from django.core.asgi import get_asgi_application
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.auth import AuthMiddlewareStack

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'doan.settings')

# Khởi tạo Django ASGI application trước để load Model
django_asgi_app = get_asgi_application()

# Import routing sau khi đã gọi get_asgi_application()
import samstore.routing

application = ProtocolTypeRouter({
    "http": django_asgi_app,
    "websocket": AuthMiddlewareStack(
        URLRouter(
            samstore.routing.websocket_urlpatterns
        )
    ),
})