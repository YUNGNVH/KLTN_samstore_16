import asyncio
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs

import google.generativeai as genai
from asgiref.sync import sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.core.cache import cache
from django.db.models import Q

# Cấu hình API Key cho Gemini
genai.configure(api_key=getattr(settings, 'GEMINI_API_KEY', ''))


class CustomerChatConsumer(AsyncWebsocketConsumer):
    _gemini_quota_blocked_until = 0.0
    _gemini_executor = ThreadPoolExecutor(max_workers=4)

    @staticmethod
    def _online_cache_key(room_id):
        return f"chat_guest_online_{room_id}"

    async def connect(self):
        self.room_name = self.scope['url_route']['kwargs'].get('room_name', 'general')
        self.room_group_name = f'chat_{self.room_name}'

        query_params = parse_qs(self.scope.get('query_string', b'').decode('utf-8'))
        self.is_staff_conn = query_params.get('role', ['guest'])[0] == 'staff'

        self.room = await self.get_or_create_room(self.room_name)

        await self.channel_layer.group_add(
            self.room_group_name,
            self.channel_name
        )
        await self.accept()

        if not self.is_staff_conn:
            is_now_online = await self._update_guest_presence(self.room_name, delta=1)
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'presence_update',
                    'room_id': self.room_name,
                    'is_online': is_now_online,
                }
            )

    async def disconnect(self, close_code):
        if not getattr(self, 'is_staff_conn', False):
            is_still_online = await self._update_guest_presence(self.room_name, delta=-1)
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'presence_update',
                    'room_id': self.room_name,
                    'is_online': is_still_online,
                }
            )

        await self.channel_layer.group_discard(
            self.room_group_name,
            self.channel_name
        )

    @sync_to_async
    def _update_guest_presence(self, room_id, delta):
        key = self._online_cache_key(room_id)
        current = int(cache.get(key, 0) or 0)
        next_val = max(0, current + delta)
        if next_val > 0:
            cache.set(key, next_val, timeout=3600)
            return True
        cache.delete(key)
        return False

    async def presence_update(self, event):
        await self.send(text_data=json.dumps({
            'type': 'presence_update',
            'room_id': event.get('room_id'),
            'is_online': bool(event.get('is_online', False)),
        }))

    async def receive(self, text_data):
        data = json.loads(text_data)

        # --- Lấy lịch sử tin nhắn (KHÔNG khóa bot ở bước này) ---
        if data.get('action') == 'fetch_history':
            history = await self.get_chat_history()
            await self.send(text_data=json.dumps({
                'history': history
            }))
            return

        user_message = data.get('message', '').strip()
        is_staff = bool(data.get('is_staff', False))
        sender_name = data.get('sender', 'Nhân viên CSKH' if is_staff else 'Khách hàng')

        # Chuẩn hóa danh sách thẻ sản phẩm nếu do nhân viên CSKH gửi kèm
        raw_products = data.get('products') if is_staff else []
        products_list = []
        if isinstance(raw_products, list):
            for p in raw_products[:4]:
                if isinstance(p, dict) and p.get('name'):
                    products_list.append({
                        'id': p.get('id'),
                        'name': str(p.get('name', '')),
                        'price': str(p.get('price', '')),
                        'image_url': str(p.get('image_url') or '/static/images/default.jpg'),
                        'slug': str(p.get('slug') or p.get('id') or ''),
                    })

        if not user_message and not products_list:
            return

        if not user_message and products_list:
            user_message = 'SamStore gửi bạn tham khảo sản phẩm này nhé:'

        # Nếu là nhân viên CSKH nhắn thật -> mới đánh dấu staff_assigned = True để nhường nhân viên
        if is_staff:
            await self.assign_staff_to_room()

        # 1. Lưu tin nhắn gửi tới vào CSDL
        await self.save_message(
            sender_name=sender_name,
            is_staff=is_staff,
            message=user_message,
            products=products_list,
        )

        # 2. Phát tin nhắn lên khung chat (Broadcast cho cả Khách & Admin)
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'chat_broadcast',
                'message': user_message,
                'is_staff': is_staff,
                'sender': sender_name,
                'products': products_list,
            }
        )

        # 3. NẾU LÀ KHÁCH NHẮN -> Kiểm tra CSKH đã tiếp nhận chưa
        if not is_staff:
            has_staff_online = await self.check_staff_online()

            if not has_staff_online:
                bot_data = await self.get_gemini_response(user_message)
                bot_reply = bot_data.get('reply', '')
                bot_products = bot_data.get('products', [])

                await self.save_message(
                    sender_name='Gemini AI',
                    is_staff=True,
                    message=bot_reply,
                    products=bot_products
                )

                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'chat_broadcast',
                        'message': bot_reply,
                        'is_staff': True,
                        'sender': 'Gemini AI',
                        'products': bot_products
                    }
                )

    async def chat_broadcast(self, event):
        await self.send(text_data=json.dumps({
            'message': event.get('message', ''),
            'is_staff': event.get('is_staff', False),
            'sender': event.get('sender', ''),
            'products': event.get('products', [])
        }))

    @sync_to_async
    def assign_staff_to_room(self):
        """Đánh dấu phòng đã có Nhân viên tiếp nhận để tạm ngắt SamBot"""
        from samstore.models import ChatRoom
        try:
            room = ChatRoom.objects.filter(room_id=self.room_name).first()
            if room and hasattr(room, 'staff_assigned') and not room.staff_assigned:
                ChatRoom.objects.filter(pk=room.pk).update(staff_assigned=True)
        except Exception as e:
            print(f"[Chat] Lỗi gán staff_assigned: {e}")

    @sync_to_async
    def get_chat_history(self):
        from samstore.models import ChatMessage

        messages = ChatMessage.objects.filter(room=self.room).order_by('timestamp')

        return [
            {
                'sender': msg.sender_name,
                'message': msg.message,
                'is_staff': msg.is_staff,
                'products': getattr(msg, 'products', []),
                'timestamp': msg.timestamp.strftime("%H:%M %d/%m/%Y") if hasattr(msg, 'timestamp') and msg.timestamp else ''
            }
            for msg in messages
        ]

    @sync_to_async
    def check_staff_online(self):
        from samstore.models import ChatRoom
        try:
            room = ChatRoom.objects.filter(room_id=self.room_name).first()
            if not room or not room.is_active:
                return False
            return bool(getattr(room, 'staff_assigned', False))
        except Exception:
            return False

    @sync_to_async
    def get_or_create_room(self, room_id):
        from samstore.models import ChatRoom

        user = self.scope.get('user')
        if user and getattr(user, 'is_authenticated', False):
            full_name = (user.get_full_name() or '').strip()
            display_name = full_name or user.username
        else:
            display_name = 'guest'

        room, created = ChatRoom.objects.get_or_create(
            room_id=room_id,
            defaults={
                'customer_name': display_name,
                'is_active': True,
                'staff_assigned': False,
            },
        )

        update_fields = []
        if not created and not room.is_active:
            room.is_active = True
            room.staff_assigned = False
            update_fields.extend(['is_active', 'staff_assigned'])

        # Nếu khách đã đăng nhập thì cập nhật tên tài khoản vào phòng; nếu là khách vãng lai thì giữ 'guest'
        if user and getattr(user, 'is_authenticated', False):
            if room.customer_name != display_name:
                room.customer_name = display_name
                update_fields.append('customer_name')
        elif not room.customer_name or room.customer_name.startswith('Khách #'):
            room.customer_name = 'guest'
            update_fields.append('customer_name')

        if update_fields:
            room.save(update_fields=update_fields)

        return room

    @sync_to_async
    def save_message(self, sender_name, is_staff, message, products=None):
        from samstore.models import ChatMessage
        return ChatMessage.objects.create(
            room=self.room,
            sender_name=sender_name,
            is_staff=is_staff,
            message=message,
            products=products or []
        )

    @staticmethod
    def _parse_price_vnd(num_str, unit_str):
        val = float(num_str.replace(',', '.'))
        unit = (unit_str or '').lower().strip()
        if unit in ('k', 'ngàn', 'nghìn'):
            return val * 1_000
        return val if val >= 100_000 else val * 1_000_000

    @classmethod
    def _extract_price_range(cls, text):
        t = text.lower()
        num_unit = r'(\d+(?:[.,]\d+)?)\s*(triệu|tr|m|ngàn|nghìn|k)?'

        range_match = re.search(rf'(?:từ\s*)?{num_unit}\s*(?:đến|tới|-|~)\s*{num_unit}', t)
        if range_match:
            p1 = cls._parse_price_vnd(range_match.group(1), range_match.group(2))
            p2 = cls._parse_price_vnd(range_match.group(3), range_match.group(4))
            return (min(p1, p2), max(p1, p2))

        max_match = re.search(rf'(?:dưới|tối đa|nhỏ hơn|ít hơn|<=)\s*{num_unit}', t)
        if max_match:
            return (None, cls._parse_price_vnd(max_match.group(1), max_match.group(2)))

        min_match = re.search(rf'(?:trên|hơn|>=)\s*{num_unit}', t)
        if min_match:
            return (cls._parse_price_vnd(min_match.group(1), min_match.group(2)), None)

        approx_match = re.search(rf'(?:khoảng|tầm|chừng|cỡ|độ)\s*{num_unit}', t)
        if approx_match:
            center = cls._parse_price_vnd(approx_match.group(1), approx_match.group(2))
            margin = max(center * 0.2, 1_000_000)
            return (max(0, center - margin), center + margin)

        return (None, None)

    @staticmethod
    def _is_greeting_message(msg_clean):
        exact_greetings = {'hi', 'hello', 'chào', 'alo', 'xin chào', 'chào shop', 'chào ad', 'hi shop', 'hello shop'}
        if msg_clean in exact_greetings:
            return True
        product_signals = [
            'điện thoại', 'phone', 'galaxy', 'tab', 'watch', 'buds', 'tai nghe', 'đồng hồ',
            'máy tính bảng', 'ốp', 'miếng dán', 'sạc', 'cáp', 'phụ kiện', 'care+', 'care plus',
            'giá', 'triệu', 'tr', 'mua', 'tư vấn', 'tìm'
        ]
        if any(sig in msg_clean for sig in product_signals):
            return False
        return bool(re.match(r'^(hi|hello|xin chào|chào|alo)(\s+(shop|ad|bạn|ơi|em|ạ))?[.!?]*$', msg_clean))

    @staticmethod
    def _build_smart_fallback_reply(products_found, is_exact_budget):
        if not products_found:
            return "Hiện tại SamStore chưa tìm thấy sản phẩm phù hợp với yêu cầu của bạn. Bạn thử chọn dòng sản phẩm hoặc tầm giá khác để SamBot hỗ trợ nhé!"
        names = ", ".join([f"{p['name']} ({p['price']})" for p in products_found[:2]])
        if is_exact_budget:
            return f"Dạ SamStore hiện có các mẫu phù hợp như {names}. Bạn bấm vào thẻ sản phẩm bên dưới để xem chi tiết nhé!"
        return f"Hiện kho chưa có mẫu nằm đúng tầm giá bạn cần, SamBot gợi ý các mẫu gần nhất gồm {names} để bạn tham khảo nhé!"

    async def get_gemini_response(self, user_message):
        from samstore.models import Product

        products_found = []
        is_exact_budget = True
        try:
            msg_clean = user_message.strip().lower()

            # 1. Bỏ qua câu chào hỏi
            if self._is_greeting_message(msg_clean) or len(msg_clean) <= 3:
                return {
                    'reply': "Xin chào! Mình là SamBot. Bạn cần tư vấn thông tin hay giá bán sản phẩm Samsung nào hôm nay?",
                    'products': []
                }

            min_price, max_price = self._extract_price_range(msg_clean)
            has_price_filter = min_price is not None or max_price is not None

            # 2. Làm sạch từ khóa query
            stop_words = [
                'tư vấn', 'cho mình', 'mình', 'giá', 'bán', 'hỏi', 'xem', 'bao nhiêu', 'cần',
                'mua', 'tìm', 'loại', 'nào', 'tốt', 'nhất', 'rẻ', 'với', 'nhé', 'ạ', 'có', 'không',
                'hay', 'hoặc', 'gói', 'bảo hành', 'samsung', 'galaxy',
                'dưới', 'trên', 'khoảng', 'tầm', 'từ', 'đến', 'triệu', 'tr', 'm',
                'ngàn', 'nghìn', 'k'
            ]
            search_text = msg_clean
            for sw in stop_words:
                search_text = re.sub(rf'(?<!\w){re.escape(sw)}(?!\w)', ' ', search_text)
            search_text = re.sub(r'\d+(?:[.,]\d+)?', ' ', search_text)
            search_text = re.sub(r'\s+', ' ', search_text).strip()

            @sync_to_async
            def search_products(raw_msg, query_str, p_min, p_max, has_budget):
                raw = raw_msg.lower()
                q = query_str.lower()

                # Chặn các ngành hàng SamStore không kinh doanh
                unsupported_items = ['laptop', 'máy tính xách tay', 'máy ảnh', 'camera rời', 'tivi', 'tv', 'tủ lạnh',
                                     'máy giặt']
                if any(u in raw for u in unsupported_items):
                    return [], True

                is_accessory = (
                        Q(category__name__icontains='phụ kiện')
                        | Q(name__icontains='miếng dán')
                        | Q(name__icontains='ốp lưng')
                        | Q(name__icontains='bao da')
                        | Q(name__icontains='củ sạc')
                        | Q(name__icontains='sạc ')
                        | Q(name__icontains='sạc dự phòng')
                        | Q(name__icontains='cáp ')
                        | Q(name__icontains='hộp đựng')
                        | Q(name__icontains='dây đeo')
                        | Q(name__icontains='smarttag')
                        | Q(name__icontains='thẻ nhớ')
                        | Q(name__icontains='bàn phím')
                )
                is_service = (
                        Q(category__name__icontains='dịch vụ')
                        | Q(name__icontains='care')
                        | Q(name__icontains='office')
                        | Q(name__icontains='sim ')
                        | Q(name__icontains='kit ')
                )

                base_qs = Product.objects.select_related('category').all()
                if hasattr(Product, 'stock'):
                    in_stock = base_qs.filter(stock__gt=0)
                    if in_stock.exists():
                        base_qs = in_stock

                category_qs = None
                matched_by_keyword = False

                # 1. Dịch vụ cụ thể (bắt cả "care+" lẫn "care plus")
                if 'care' in raw:
                    category_qs = base_qs.filter(Q(name__icontains='care'))
                    matched_by_keyword = True
                elif any(k in raw for k in ['dịch vụ', 'office', 'microsoft 365', 'sim']):
                    category_qs = base_qs.filter(is_service)
                    matched_by_keyword = True

                # 2. Phụ kiện cụ thể
                elif any(k in raw for k in ['củ sạc', 'sạc dự phòng', 'sạc', 'cáp']):
                    specific_q = Q()
                    if 'củ sạc' in raw or 'sạc' in raw:
                        specific_q |= Q(name__icontains='sạc')
                    if 'cáp' in raw:
                        specific_q |= Q(name__icontains='cáp')
                    category_qs = base_qs.filter(specific_q)
                    matched_by_keyword = True
                elif any(k in raw for k in ['ốp lưng', 'bao da', 'miếng dán']):
                    specific_q = Q()
                    if 'ốp lưng' in raw or 'ốp' in raw:
                        specific_q |= Q(name__icontains='ốp')
                    if 'bao da' in raw:
                        specific_q |= Q(name__icontains='bao da')
                    if 'miếng dán' in raw or 'dán' in raw:
                        specific_q |= Q(name__icontains='dán')
                    category_qs = base_qs.filter(specific_q)
                    matched_by_keyword = True
                elif any(k in raw for k in ['phụ kiện', 'smarttag', 'thẻ nhớ', 'dây đeo', 'hộp đựng', 'bàn phím']):
                    category_qs = base_qs.filter(is_accessory)
                    matched_by_keyword = True

                # 3. Hệ sinh thái & Điện thoại (gồm cả câu hỏi tư vấn nhu cầu chơi game / pin trâu)
                elif any(k in raw for k in ['buds', 'tai nghe']):
                    category_qs = base_qs.filter(
                        Q(name__icontains='buds') | Q(category__name__icontains='buds')
                    ).exclude(is_accessory | is_service)
                    matched_by_keyword = True
                elif any(k in raw for k in ['watch', 'đồng hồ', 'fit']):
                    category_qs = base_qs.filter(
                        Q(name__icontains='watch') | Q(name__icontains='fit') | Q(category__name__icontains='watch')
                    ).exclude(is_accessory | is_service)
                    matched_by_keyword = True
                elif any(k in raw for k in ['tab', 'máy tính bảng', 'tablet']):
                    category_qs = base_qs.filter(
                        Q(name__icontains='tab') | Q(category__name__icontains='tab')
                    ).exclude(is_accessory | is_service)
                    matched_by_keyword = True
                elif (
                        any(k in raw for k in [
                            'điện thoại', 'phone', 'smartphone', 'galaxy s', 'galaxy a', 'galaxy z',
                            'z fold', 'z flip', 'chơi game', 'bền pin', 'pin trâu', 'máy nào'
                        ])
                        or re.search(r'\b(s2\d|a\d{2}|z\s*fold\d*|z\s*flip\d*)\b', raw)
                ):
                    category_qs = base_qs.exclude(
                        is_accessory
                        | is_service
                        | Q(name__icontains='watch')
                        | Q(name__icontains='fit')
                        | Q(name__icontains='tab')
                        | Q(name__icontains='buds')
                        | Q(category__name__icontains='watch')
                        | Q(category__name__icontains='tab')
                        | Q(category__name__icontains='buds')
                    )
                    matched_by_keyword = True

                if category_qs is not None:
                    matched = category_qs
                    series_match = re.search(
                        r'\b(galaxy\s*[asz]|z\s*fold\s*\d*|z\s*flip\s*\d*|s2\d(?:\s*(?:ultra|plus|\+|fe))?|a\d{2}(?:\s*5g)?|watch\s*\d*|tab\s*[sa]\d*|buds\s*\d*(?:\s*pro|\s*fe|\s*core)?)\b',
                        raw
                    )
                    if series_match:
                        series_kw = re.sub(r'\s+', ' ', series_match.group(1)).strip()
                        sub = matched.filter(name__icontains=series_kw)
                        if sub.exists():
                            matched = sub
                else:
                    tokens = [t for t in q.split() if len(t) >= 2]
                    if tokens:
                        matched = base_qs
                        for tk in tokens:
                            matched = matched.filter(Q(name__icontains=tk) | Q(category__name__icontains=tk))
                        matched_by_keyword = matched.exists()
                    else:
                        matched = Product.objects.none()

                if not matched_by_keyword and not has_budget:
                    return [], True

                price_qs = matched
                if p_min is not None:
                    price_qs = price_qs.filter(price__gte=p_min)
                if p_max is not None:
                    price_qs = price_qs.filter(price__lte=p_max)

                exact = True
                if price_qs.exists():
                    final_qs = price_qs.order_by('price')[:5]
                elif has_budget and matched.exists():
                    exact = False
                    if p_max is not None:
                        final_qs = matched.order_by('price')[:3]
                    else:
                        final_qs = matched.order_by('-price')[:3]
                else:
                    final_qs = Product.objects.none()

                product_data = []
                for p in final_qs:
                    product_data.append({
                        'id': p.id,
                        'name': p.name,
                        'price': f"{p.price:,.0f} VNĐ" if p.price is not None else "Liên hệ",
                        'image_url': p.image.url if p.image else '/static/images/default.jpg',
                        'slug': p.slug,
                    })
                return product_data, exact

            products_found, is_exact_budget = await search_products(
                msg_clean, search_text, min_price, max_price, has_price_filter
            )

            if not products_found:
                return {
                    'reply': "Hiện tại SamStore chưa tìm thấy sản phẩm phù hợp với yêu cầu của bạn. Bạn thử chọn dòng sản phẩm hoặc tầm giá khác để SamBot hỗ trợ nhé!",
                    'products': []
                }

            context_str = "\n".join([f"- {p['name']}: {p['price']}" for p in products_found])
            budget_note = (
                "Các sản phẩm dưới đây khớp đúng tầm giá khách hỏi."
                if is_exact_budget
                else "Kho hiện chưa có mẫu nào nằm đúng tầm giá khách hỏi; danh sách dưới đây là các mẫu cùng dòng có mức giá gần nhất để gợi ý thay thế (hãy nói rõ điều này một cách lịch sự)."
            )

            prompt = f"""[BỐ CẢNH CỬA HÀNG SAMSTORE]
Bạn là SamBot - Trợ lý tư vấn bán hàng trực tuyến của cửa hàng SamStore.

[GHI CHÚ TÌM KIẾM]
{budget_note}

[DANH SÁCH SẢN PHẨM KHỚP TRONG KHO]
{context_str}

[CÂU HỎI CỦA KHÁCH HÀNG]
"{user_message}"

[HƯỚNG DẪN TRẢ LỜI BẮT BUỘC]
- Chỉ dựa vào danh sách sản phẩm trong kho ở trên để tư vấn, tuyệt đối không bịa thêm tên máy hay giá ngoài danh sách.
- Trả lời thân thiện, tự nhiên, đầy đủ ý trong 2 đến 3 câu hoàn chỉnh bằng tiếng Việt.
- Không lặp lại nguyên văn câu hỏi của khách, không thêm tiêu đề thừa."""

            reply_text = ""
            if time.time() >= CustomerChatConsumer._gemini_quota_blocked_until:
                api_key = getattr(settings, 'GEMINI_API_KEY', '')
                model_name = getattr(settings, 'GEMINI_MODEL', 'gemini-3.8-flash')
                if api_key:
                    genai.configure(api_key=api_key)

                model = genai.GenerativeModel(
                    model_name,
                    generation_config={"temperature": 0.2, "max_output_tokens": 300}
                )

                loop = asyncio.get_running_loop()
                try:
                    response = await asyncio.wait_for(
                        loop.run_in_executor(
                            CustomerChatConsumer._gemini_executor,
                            lambda: model.generate_content(prompt)
                        ),
                        timeout=6.0
                    )
                    reply_text = response.text.strip() if response and response.text else ""
                except asyncio.TimeoutError:
                    print("[SamBot] Gemini phản hồi quá 6s, dùng gợi ý từ kho để tránh treo chat.")
                    reply_text = ""
                except Exception as api_err:
                    err_str = str(api_err)
                    if "429" in err_str or "ResourceExhausted" in type(api_err).__name__:
                        CustomerChatConsumer._gemini_quota_blocked_until = time.time() + 12 * 3600
                    print(f"[SamBot] Lỗi gọi Gemini: {type(api_err).__name__} - {api_err}")
                    reply_text = ""

            if not reply_text or "maintain" in reply_text.lower():
                reply_text = self._build_smart_fallback_reply(products_found, is_exact_budget)

            return {
                'reply': reply_text,
                'products': products_found
            }

        except asyncio.TimeoutError:
            return {
                'reply': self._build_smart_fallback_reply(products_found, is_exact_budget),
                'products': products_found
            }
        except Exception as e:
            print("================ ERROR GEMINI API ================")
            print(f"Lỗi: {type(e).__name__} - {e}")
            print("==================================================")
            return {
                'reply': self._build_smart_fallback_reply(products_found, is_exact_budget),
                'products': products_found
            }


# --- BỔ SUNG: WEBSOCKET THÔNG BÁO THỜI GIAN THỰC CHO ADMIN ---
class AdminNotificationConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.room_group_name = 'admin_notifications'

        await self.channel_layer.group_add(
            self.room_group_name,
            self.channel_name
        )
        await self.accept()

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard(
            self.room_group_name,
            self.channel_name
        )

    async def send_order_notification(self, event):
        await self.send(text_data=json.dumps({
            'order_id': event.get('order_id'),
            'customer_name': event.get('customer_name'),
            'total_price': event.get('total_price'),
            'message': event.get('message')
        }))