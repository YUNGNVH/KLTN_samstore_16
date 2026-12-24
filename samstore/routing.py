# samstore/routing.py
from django.urls import re_path
from . import customer

websocket_urlpatterns = [
    re_path(
        r'ws/chat/(?P<room_name>[\w-]+)/$', customer.CustomerChatConsumer.as_asgi()
    ),
    # Bổ sung đường dẫn WebSocket thông báo đơn hàng cho Admin
    re_path(
        r'ws/admin/notifications/$', customer.AdminNotificationConsumer.as_asgi()
    ),
]