import json
import re
import openpyxl
from django.http import Http404
from decimal import Decimal
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
from openpyxl.utils import get_column_letter
from django.http import HttpResponse
from django.utils import timezone
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.html import strip_tags
from django.shortcuts import redirect, render
from django.conf import settings
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django_otp.decorators import otp_required
from django.db.models.functions import TruncMonth, TruncDay
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth import login, logout
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm
from django.contrib import messages
from django.http import JsonResponse
from django.contrib.admin.views.decorators import staff_member_required
from django.views.decorators.http import require_POST
from django.db.models import Sum, Count, Q, F
from django.views.decorators.csrf import csrf_exempt
from django.core.paginator import Paginator
from .models import Product, StoreSetting, Notification, Order, OrderItem, Review, TradeInDevice, TradeInRequest, Category, Article, ArticleCategory, UserProfile, Address, ProductBundle
from .forms import OrderCreateForm
from .cart import Cart
from django.contrib.auth import get_user_model
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from .forms import CustomRegisterForm # Nhớ import form vừa tạo ở trên
import google.generativeai as genai
from django.db.models import Q
from .vnpay import VNPay
from .momo import MoMoPay
from datetime import datetime
from .models import ChatRoom, SupportTicket, ChatMessage
from django.core.cache import cache
from .models import Coupon
from django.contrib.auth.models import User
from channels.layers import get_channel_layer
from asgiref.sync import async_to_sync
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from .models import NewsletterSubscriber
from django.core.mail import send_mail
from .models import NewsletterCouponDispatch
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from django.db import transaction
# Lấy API Key từ settings.py truyền sang cho Gemini
genai.configure(api_key=settings.GEMINI_API_KEY)
_REC_AI_EXECUTOR = ThreadPoolExecutor(max_workers=4)

def extract_budget(text):
    """Trích xuất khoảng giá từ câu hỏi"""
    text = text.lower()
    min_price, max_price = None, None

    under_match = re.search(r'(dưới|<|thấp hơn|tối đa|tầm)\s*(\d+(?:[\.,]\d+)?)\s*(triệu|tr|k|trăm)?', text)
    if under_match:
        val = float(under_match.group(2).replace(',', '.'))
        unit = under_match.group(3)
        if unit in ['triệu', 'tr']:
            max_price = int(val * 1_000_000)
        elif unit in ['k', 'trăm']:
            max_price = int(val * 1_000) if unit == 'k' else int(val * 100_000)
        elif val <= 100:
            max_price = int(val * 1_000_000)

    range_match = re.search(r'(từ|khoảng)\s*(\d+)\s*(tr|triệu)?\s*(đến|-)\s*(\d+)\s*(tr|triệu)', text)
    if range_match:
        v1, v2 = float(range_match.group(2)), float(range_match.group(5))
        mult = 1_000_000 if range_match.group(6) in ['tr', 'triệu'] else 1_000
        min_price, max_price = int(v1 * mult), int(v2 * mult)

    return min_price, max_price


@csrf_exempt
def chatbot_api(request):
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            user_message = data.get("message", "").strip()
            history = data.get("history", [])

            if not user_message:
                return JsonResponse({"status": "error", "message": "Tin nhắn rỗng"}, status=400)

            # -----------------------------------------------------------------
            # 1. ĐỒNG BỘ CSKH: TỰ ĐỘNG LƯU TIN NHẮN CỦA KHÁCH VÀO DATABASE
            # -----------------------------------------------------------------
            room = None
            try:
                from .models import ChatMessage, ChatRoom
                session_key = request.session.session_key or "gener"
                room_name = f"Khách #{session_key[:5]}"
                room, _ = ChatRoom.objects.get_or_create(name=room_name)

                ChatMessage.objects.create(
                    room=room,
                    sender_type='user',
                    content=user_message
                )
            except Exception:
                pass  # Bỏ qua nếu cấu hình Model Chat nằm ở app khác

            # 2. TÁCH TỪ CHỮ VÀ SỐ ("buds4" -> "buds 4")
            normalized_msg = re.sub(r'([a-zA-Z]+)(\d+)', r'\1 \2', user_message)
            msg_lower = normalized_msg.lower()

            # 3. PHÂN LOẠI DANH MỤC (INTENT DETECTION)
            is_phone_intent = any(w in msg_lower for w in ['điện thoại', 'phone', 'máy', 'smartphone'])
            is_tablet_intent = any(w in msg_lower for w in ['máy tính bảng', 'tab', 'tablet', 'ipad'])
            is_headphone_intent = any(w in msg_lower for w in ['tai nghe', 'buds', 'headphone', 'airpods'])
            is_watch_intent = any(w in msg_lower for w in ['đồng hồ', 'watch', 'fit'])

            # 4. LỌC DANH SÁCH BẮT ĐẦU (BASE QUERYSET)
            base_qs = Product.objects.all()
            if hasattr(Product, 'stock'):
                base_qs = base_qs.filter(stock__gt=0)

            if is_phone_intent:
                base_qs = base_qs.exclude(
                    Q(name__icontains='tab') | Q(name__icontains='watch') | Q(name__icontains='fit') |
                    Q(name__icontains='buds') | Q(name__icontains='tai nghe') | Q(name__icontains='đồng hồ') |
                    Q(name__icontains='máy tính bảng') | Q(category__name__icontains='phụ kiện')
                )
            elif is_tablet_intent:
                base_qs = base_qs.filter(
                    Q(name__icontains='tab') | Q(category__name__icontains='tab') | Q(name__icontains='ipad'))
            elif is_headphone_intent:
                base_qs = base_qs.filter(
                    Q(name__icontains='buds') | Q(name__icontains='tai nghe') | Q(category__name__icontains='buds'))
            elif is_watch_intent:
                base_qs = base_qs.filter(
                    Q(name__icontains='watch') | Q(name__icontains='đồng hồ') | Q(name__icontains='fit'))

            # Lọc giá (Nếu có hàm extract_budget)
            try:
                min_p, max_p = extract_budget(user_message)
                if min_p is not None:
                    base_qs = base_qs.filter(price__gte=min_p)
                if max_p is not None:
                    base_qs = base_qs.filter(price__lte=max_p)
            except NameError:
                min_p, max_p = None, None

            # 5. XỬ LÝ HỎI NỐI TIẾP ("mẫu này", "cái này")
            relative_words = ['mẫu này', 'cái này', 'mẫu thứ', 'cái đó', 'nó', 'bản này', 'giá sao', 'bao nhiêu',
                              'mấy tiền', 'con này']
            is_follow_up = any(rw in msg_lower for rw in relative_words)

            matching_products = []
            if is_follow_up and history:
                last_bot_text = ""
                last_user_text = ""
                for h in reversed(history):
                    if h.get('role') == 'assistant' and not last_bot_text:
                        last_bot_text = h.get('content', '')
                    elif h.get('role') == 'user' and not last_user_text:
                        last_user_text = h.get('content', '')

                if last_bot_text:
                    for prod in base_qs:
                        if prod.name.lower() in last_bot_text.lower():
                            matching_products.append(prod)

                if not matching_products and last_user_text:
                    user_prev_norm = re.sub(r'([a-zA-Z]+)(\d+)', r'\1 \2', last_user_text)
                    for prod in base_qs:
                        prod_words = [w.lower() for w in re.findall(r'\w+', prod.name) if len(w) > 2]
                        if any(w in user_prev_norm.lower() for w in prod_words):
                            matching_products.append(prod)

            # 6. TÌM KIẾM THEO TỪ KHÓA BẮT BUỘC (AND logic)
            clean_text = re.sub(r'(dưới|<|thấp hơn|tối đa|tầm|từ|đến|-|\d+\s*(tr|triệu|k)?)', '',
                                normalized_msg.lower())
            stopwords = {'có', 'không', 'bạn', 'em', 'cho', 'mình', 'hỏi', 'giá', 'bán', 'bên', 'shop', 'store', 'xem',
                         'tư', 'vấn', 'sản', 'phẩm', 'nhé', 'ạ', 'gì', 'bao', 'nhiêu', 'vậy', 'samsung', 'mẫu', 'này',
                         'cái', 'đó', 'nó', 'điện', 'thoại', 'tai', 'nghe', 'đồng', 'hồ', 'máy', 'tính', 'bảng', 'con'}
            keywords = [w for w in re.findall(r'\w+', clean_text) if w not in stopwords and len(w) > 1]

            if not matching_products and keywords:
                kw_q = Q()
                for kw in keywords:
                    kw_q &= (Q(name__icontains=kw) | Q(category__name__icontains=kw))
                matched_qs = base_qs.filter(kw_q).distinct()
                if matched_qs.exists():
                    matching_products = list(matched_qs[:6])

            if not matching_products and not keywords and (
                    is_phone_intent or is_tablet_intent or is_headphone_intent or is_watch_intent or min_p or max_p):
                matching_products = list(base_qs[:6])

            # Trong chatbot_api (phần tạo products_metadata):
            products_metadata = []
            for p in matching_products:
                img_url = p.image.url if hasattr(p, 'image') and p.image else ""

                # Ép lấy p.slug, nếu DB chưa có slug thì lấy ID chuyển thành chuỗi
                prod_slug = str(p.slug) if (hasattr(p, 'slug') and p.slug) else str(p.id)

                products_metadata.append({
                    "id": p.id,
                    "name": p.name,
                    "price": f"{p.price:,.0f} VNĐ",
                    "image": img_url,
                    "image_url": img_url,
                    "slug": prod_slug
                })

            if matching_products:
                context_lines = [f"- {p.name}: Giá {p.price:,.0f} VNĐ (Trạng thái: CÒN HÀNG)" for p in
                                 matching_products]
                context_data = "\n".join(context_lines)
            else:
                context_data = "KHÔNG TÌM THẤY SẢN PHẨM PHÙ HỢP TRONG CƠ SỞ DỮ LIỆU."

            recent_history = ""
            if history:
                recent_history = "LỊCH SỬ TRÒ CHUYỆN GẦN ĐÂY:\n" + "\n".join(
                    [f"{h['role'].upper()}: {h['content']}" for h in history[-4:]])

            system_prompt = f"""
            Bạn là SamBot, tư vấn viên bán hàng của SAMSTORE.

            {recent_history}

            DANH SÁCH SẢN PHẨM TRONG KHO LIÊN QUAN ĐẾN CÂU HỎI:
            {context_data}

            KHÁCH HÀNG HỎI: "{user_message}"

            QUY TẮC BẮT BUỘC:
            1. Nếu danh sách trên có sản phẩm, KHẲNG ĐỊNH CÒN HÀNG và báo giá theo danh sách.
            2. Nếu danh sách báo "KHÔNG TÌM THẤY...", hãy lịch sự báo shop tạm hết/chưa có mẫu này và gợi ý dòng khác.
            3. Khi khách hỏi câu nối tiếp ("mẫu này", "cái này"), trả lời đúng theo tên sản phẩm có trong "DANH SÁCH SẢN PHẨM TRONG KHO".
            4. Trả lời thân thiện, ngắn gọn (dưới 3 câu).
            """

            # 8. GỌI GEMINI API (GIỮ NGUYÊN DANH SÁCH MODEL CỦA BẠN)
            available_models = ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-pro"]
            reply_text = ""
            for model_name in available_models:
                try:
                    model = genai.GenerativeModel(model_name)
                    response = model.generate_content(system_prompt)
                    if response and response.text:
                        reply_text = response.text
                        break
                except Exception:
                    continue

            if not reply_text:
                reply_text = "Dạ SamBot đã tìm thấy các sản phẩm phù hợp bên dưới, bạn tham khảo nhé!"

            # -----------------------------------------------------------------
            # 9. ĐỒNG BỘ CSKH: TỰ ĐỘNG LƯU PHẢN HỒI CỦA BOT VÀO DATABASE
            # -----------------------------------------------------------------
            if room:
                try:
                    ChatMessage.objects.create(
                        room=room,
                        sender_type='ai',
                        content=reply_text
                    )
                except Exception:
                    pass

            return JsonResponse({
                "status": "success",
                "reply": reply_text,
                "products": products_metadata
            })

        except Exception as e:
            return JsonResponse({"status": "error", "message": str(e)}, status=200)

    return JsonResponse({"status": "error", "message": "Invalid method"}, status=405)

def clean_number(value):
    """Hàm phụ trợ: Làm sạch chuỗi giá tiền (bỏ dấu chấm, phẩy, chữ VNĐ) để chuyển về Decimal"""
    if isinstance(value, (int, float, Decimal)):
        return value
    cleaned = (
        str(value).replace('.', '').replace(',', '').replace('VNĐ', '').strip()
    )
    return Decimal(cleaned) if cleaned else Decimal(0)

# ==========================================
# 1. CÁC HÀM XỬ LÝ GIAO DIỆN CHÍNH
# ==========================================

def new_products(request):
    # Lấy toàn bộ sản phẩm xếp từ mới nhất xuống cũ nhất
    products = Product.objects.all().order_by('-id')
    return render(request, 'samstore/new_products.html', {'products': products})


def home(request):
    # 1. Lấy dữ liệu lọc từ URL query (GET) khi sếp bấm nút "Xem kết quả"
    selected_ram = request.GET.get('ram')
    selected_rom = request.GET.get('rom')
    price_range = request.GET.get('price')

    # KHỞI TẠO BIẾN GỐC (Bắt buộc để hết lỗi UnboundLocalError)
    products = Product.objects.all()

    # Trạng thái kiểm tra xem người dùng có đang lọc sản phẩm hay không
    is_filtering = bool(selected_ram or selected_rom or price_range)

    if is_filtering:
        if selected_ram:
            products = products.filter(
                specifications__name__icontains='RAM',
                specifications__value__icontains=selected_ram
            ).distinct()

        if selected_rom:
            products = products.filter(
                specifications__name__icontains='bộ nhớ',
                specifications__value__icontains=selected_rom
            ).distinct()

        if price_range:
            if price_range in ['duoi-10tr', 'under_10m']:
                products = products.filter(price__lt=10000000)
            elif price_range in ['10tr-20tr', '10m_20m']:
                products = products.filter(price__gte=10000000, price__lte=20000000)
            elif price_range in ['20tr-30tr', '20m_30m']:
                products = products.filter(price__gte=20000000, price__lte=30000000)
            elif price_range in ['tren-30tr', 'over_30m']:
                products = products.filter(price__gt=30000000)

    # 2. Luồng dữ liệu hiển thị mặc định theo danh mục ban đầu của sếp
    new_products = Product.objects.filter(is_new=True).order_by('-created_at')[:15]
    galaxy_products = Product.objects.filter(category__name__icontains='Samsung Galaxy')[:15]
    watch_products = Product.objects.filter(category__name__icontains='Galaxy Watch')[:15]
    tab_products = Product.objects.filter(category__name__icontains='Galaxy Tab')[:15]
    buds_products = Product.objects.filter(category__name__icontains='Galaxy Buds')[:15]
    phu_kien_products = Product.objects.filter(category__name__icontains='Phụ kiện')[:15]

    # Danh sách hiển thị trên giao diện nút bấm lọc giống TGDD
    all_rams = ['4GB', '6GB', '8GB', '12GB', '16GB', '24GB']
    all_roms = ['64GB', '128GB', '256GB', '512GB', '1TB']

    context = {
        'products': products.order_by('-created_at'),
        'is_filtering': is_filtering,
        'new_products': new_products,
        'galaxy_products': galaxy_products,
        'watch_products': watch_products,
        'tab_products': tab_products,
        'buds_products': buds_products,
        'phu_kien_products': phu_kien_products,
        'all_rams': all_rams,
        'all_roms': all_roms,
        'selected_ram': selected_ram,
        'selected_rom': selected_rom,
        'price_range': price_range,
    }
    return render(request, 'samstore/index.html', context)


def _call_gemini_recommendation(prompt):
    model_name = getattr(settings, 'GEMINI_MODEL', 'gemini-3.8-flash')
    fallback_models = [model_name, 'gemini-3.6-flash', 'gemini-3.5-flash-lite']
    seen = set()
    for m_name in fallback_models:
        if not m_name or m_name in seen:
            continue
        seen.add(m_name)
        try:
            model = genai.GenerativeModel(
                m_name,
                generation_config={"temperature": 0.2, "max_output_tokens": 100}
            )
            response = model.generate_content(prompt)
            if response and response.text:
                return response.text.strip()
        except Exception:
            continue
    return ""


def get_ai_recommendations(request, product):
    """Sử dụng Google Gemini AI phân tích ngữ cảnh phong phú: sản phẩm đang xem, lịch sử mua hàng, từ khóa tìm kiếm kèm Cache"""
    user_id = request.user.id if request.user.is_authenticated else 'guest'
    cache_key = f'ai_recs_user_{user_id}_prod_{product.id}'

    cached_result = cache.get(cache_key)
    if cached_result is not None:
        return cached_result

    try:
        cat_name = product.category.name if product.category else 'N/A'
        context_parts = [f"Khách đang xem sản phẩm: {product.name} (Giá: {product.price:,.0f} VNĐ, Danh mục: {cat_name})."]

        if request.user.is_authenticated:
            user_orders = Order.objects.filter(user=request.user).prefetch_related('items__product').order_by('-created_at')[:3]
            purchased_items = [item.product.name for order in user_orders for item in order.items.all() if item.product]
            if purchased_items:
                context_parts.append(f"Lịch sử khách đã mua gần đây: {', '.join(set(purchased_items))}.")

        search_query = request.session.get('last_search_query', '')
        if search_query:
            context_parts.append(f"Từ khóa khách vừa tìm kiếm trên hệ thống: '{search_query}'.")

        candidates = list(
            Product.objects.select_related('category')
            .exclude(id=product.id)
            .order_by('-view_count')[:15]
        )
        if not candidates:
            fallback = list(
                Product.objects.select_related('category')
                .filter(category=product.category)
                .exclude(id=product.id)
                .order_by('-id')[:4]
            )
            return fallback

        candidate_list_str = "\n".join([
            f"- ID: {p.id} | Tên: {p.name} | Giá: {p.price:,.0f} VNĐ | Danh mục: {p.category.name if p.category else 'N/A'}"
            for p in candidates
        ])

        prompt = f"""
    Bạn là hệ thống gợi ý sản phẩm thông minh của cửa hàng điện tử SAMSTORE.
    Ngữ cảnh và hành vi khách hàng hiện tại:
    {chr(10).join(context_parts)}

    Dưới đây là danh sách các sản phẩm có sẵn trong kho:
    {candidate_list_str}

    Nhiệm vụ: Hãy chọn ra ĐÚNG 4 sản phẩm phù hợp nhất với thị hiếu và hành vi của khách hàng từ danh sách trên.
    QUY TẮC BẮT BUỘC:
    - Chỉ trả về danh sách các ID sản phẩm, định dạng thuần túy là các số nguyên cách nhau bằng dấu phẩy (Ví dụ: 12, 15, 20, 25).
    - Không giải thích, không thêm chữ, không dùng định dạng markdown ngoài dãy số ID.
    """

        future = _REC_AI_EXECUTOR.submit(_call_gemini_recommendation, prompt)
        try:
            response_text = future.result(timeout=2.5)
        except FuturesTimeoutError:
            response_text = ""

        ids = [int(x) for x in re.findall(r'\d+', response_text)]
        if ids:
            products_map = {p.id: p for p in Product.objects.select_related('category').filter(id__in=ids)}
            ordered_products = [products_map[pk] for pk in ids if pk in products_map]
            if ordered_products:
                result = ordered_products[:4]
                cache.set(cache_key, result, 3600)
                return result
    except Exception as e:
        print("Lỗi AI Recommendation:", e)

    fallback_result = list(
        Product.objects.select_related('category')
        .filter(category=product.category)
        .exclude(id=product.id)
        .order_by('-view_count', '-id')[:4]
    )
    if not fallback_result:
        fallback_result = list(
            Product.objects.select_related('category')
            .exclude(id=product.id)
            .order_by('-view_count', '-id')[:4]
        )
    cache.set(cache_key, fallback_result, 600)
    return fallback_result

def product_detail(request, slug):
    product = Product.objects.select_related('category').filter(slug=slug).first()
    if not product and slug.isdigit():
        product = Product.objects.select_related('category').filter(id=int(slug)).first()

    if not product:
        raise Http404("Sản phẩm không tồn tại")

    if not request.session.get(f'viewed_product_{product.id}'):
        Product.objects.filter(pk=product.pk).update(view_count=F('view_count') + 1)
        product.view_count = (product.view_count or 0) + 1
        request.session[f'viewed_product_{product.id}'] = True

    reviews = product.reviews.select_related('user').order_by('-created_at')
    recommended_products = get_ai_recommendations(request, product)
    bundles = product.main_bundles.select_related('bundled_product').filter(active=True)

    context = {
        'product': product,
        'reviews': reviews,
        'recommended_products': recommended_products,
        'bundles': bundles,
    }

    return render(request, 'samstore/product_detail.html', context)


def search_product(request):
    query = request.GET.get('q', '')
    results = []
    if query:
        request.session['last_search_query'] = query  # 🔥 Lưu từ khóa tìm kiếm gần nhất cho AI
        results = Product.objects.filter(Q(name__icontains=query))
    return render(request, 'samstore/search.html', {'query': query, 'results': results})


# ==========================================
# 2. CÁC HÀM XỬ LÝ GIỎ HÀNG
# ==========================================

def cart_add(request, product_id):
    cart = Cart(request)
    product = get_object_or_404(Product, id=product_id)

    try:
        quantity = max(1, int(request.POST.get('quantity', 1)))
    except (ValueError, TypeError):
        quantity = 1

    if product.stock <= 0:
        messages.error(request, f"Sản phẩm {product.name} đã hết hàng.")
        return redirect(request.META.get('HTTP_REFERER', 'home'))

    current_qty = int(cart.cart.get(str(product.id), {}).get('quantity', 0))
    if current_qty + quantity > product.stock:
        messages.warning(request, f"Chỉ còn {product.stock} sản phẩm {product.name} trong kho.")
        return redirect('cart_detail')

    cart.add(product=product, quantity=quantity)
    if 'buy_now' in request.POST:
        return redirect('cart_detail')
    return redirect(request.META.get('HTTP_REFERER', 'home'))


def cart_remove(request, product_id):
    cart = Cart(request)
    product = get_object_or_404(Product, id=product_id)
    cart.remove(product)
    return redirect('cart_detail')


def cart_update(request, product_id):
    cart = Cart(request)
    product = get_object_or_404(Product, id=product_id)
    if request.method == 'POST':
        action = request.POST.get('action')
        product_id_str = str(product.id)
        if product_id_str in cart.cart:
            current_qty = int(cart.cart[product_id_str]['quantity'])
            if action == 'add':
                if product.stock <= 0:
                    messages.error(request, f"{product.name} đã hết hàng.")
                    del cart.cart[product_id_str]
                elif current_qty + 1 > product.stock:
                    messages.warning(request, f"Kho chỉ còn {product.stock} sản phẩm.")
                else:
                    cart.cart[product_id_str]['quantity'] = current_qty + 1
            elif action == 'sub':
                if current_qty > 1:
                    cart.cart[product_id_str]['quantity'] = current_qty - 1
            cart.save()
    return redirect('cart_detail')


def cart_detail(request):
    cart = Cart(request)

    if 'bundle_discount' in request.session:
        del request.session['bundle_discount']

    raw_total = cart.get_total_price()
    try:
        total_str = str(raw_total).replace('.', '').replace('₫', '').replace(',', '').strip()
        total_price = Decimal(total_str)
    except Exception:
        total_price = Decimal('0')

    coupon_discount = Decimal('0')
    coupon_code = request.session.get('coupon_code')

    if coupon_code:
        try:
            coupon = Coupon.objects.filter(code__iexact=coupon_code).first()
            if coupon:
                percent = getattr(coupon, 'discount_percent', None) or getattr(coupon, 'percent', None)
                amount = getattr(coupon, 'discount_amount', None) or getattr(coupon, 'amount', None)
                discount_val = getattr(coupon, 'discount', None)

                if percent and Decimal(str(percent)) > 0:
                    coupon_discount = (total_price * Decimal(str(percent))) / Decimal('100')
                elif amount and Decimal(str(amount)) > 0:
                    coupon_discount = Decimal(str(amount))
                elif discount_val and Decimal(str(discount_val)) > 0:
                    val_dec = Decimal(str(discount_val))
                    if val_dec <= 100:
                        coupon_discount = (total_price * val_dec) / Decimal('100')
                    else:
                        coupon_discount = val_dec
        except Exception as e:
            print("Lỗi tính mã giảm giá giỏ hàng:", e)

    cart_qty_map = {}
    for item in cart:
        prod = item.get('product')
        if prod:
            cart_qty_map[prod.id] = cart_qty_map.get(prod.id, 0) + int(item.get('quantity', 0))

    bundle_discount = Decimal('0')
    if cart_qty_map:
        active_bundles = ProductBundle.objects.filter(
            active=True,
            main_product_id__in=cart_qty_map.keys(),
            bundled_product_id__in=cart_qty_map.keys(),
        )
        for b in active_bundles:
            pair_count = min(
                cart_qty_map.get(b.main_product_id, 0),
                cart_qty_map.get(b.bundled_product_id, 0),
            )
            if pair_count > 0:
                b_disc = Decimal(str(getattr(b, 'discount_amount', 0) or 0))
                bundle_discount += b_disc * pair_count

    discount_amount = coupon_discount + bundle_discount
    if discount_amount > total_price:
        discount_amount = total_price

    final_price = total_price - discount_amount

    personal_coupons = []
    if request.user.is_authenticated:
        coupon_filter = Q(user=request.user, sent_via_web=True)
        if request.user.email:
            coupon_filter |= Q(subscriber__email__iexact=request.user.email, sent_via_web=True)
        personal_coupons = list(
            NewsletterCouponDispatch.objects.select_related('coupon', 'subscriber')
            .filter(coupon_filter)
            .order_by('-sent_at')[:10]
        )

    raw_cart_session = request.session.get('cart')
    if isinstance(raw_cart_session, dict):
        cleaned_cart = {}
        changed = False
        for k, v in raw_cart_session.items():
            if isinstance(v, dict):
                clean_v = {
                    'quantity': int(v.get('quantity', 1)),
                    'price': str(v.get('price', '0')),
                }
                if v.get('product') is not None or not isinstance(v.get('price'), str):
                    changed = True
                cleaned_cart[str(k)] = clean_v
            else:
                changed = True
        if changed:
            request.session['cart'] = cleaned_cart
            request.session.modified = True

    context = {
        'cart': cart,
        'total_price': total_price,
        'coupon_discount': coupon_discount,
        'bundle_discount': bundle_discount,
        'discount_amount': discount_amount,
        'final_price': final_price,
        'formatted_discount_amount': f"{discount_amount:,.0f}".replace(',', '.'),
        'formatted_final_price': f"{final_price:,.0f}".replace(',', '.'),
        'personal_coupons': personal_coupons,
    }
    return render(request, 'samstore/cart_detail.html', context)


# ==========================================
# 3. CÁC HÀM QUẢN LÝ TÀI KHOẢN (AUTH)
# ==========================================

def register_user(request):
    if request.method == 'POST':
        form = UserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            messages.success(request, 'Tạo tài khoản thành công!')
            login(request, user)
            return redirect('home')
    else:
        form = UserCreationForm()
    return render(request, 'samstore/register.html', {'form': form})


def login_user(request):
    if request.method == 'POST':
        form = AuthenticationForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            return redirect('home')
    else:
        form = AuthenticationForm()
    return render(request, 'samstore/login.html', {'form': form})


def logout_user(request):
    logout(request)
    return redirect('home')


# ==========================================
# 4. CÁC HÀM XỬ LÝ THANH TOÁN & ĐƠN HÀNG
# ==========================================
def checkout(request):
    cart = Cart(request)

    if len(cart) == 0:
        return redirect('cart_detail')

    if 'bundle_discount' in request.session:
        del request.session['bundle_discount']

    raw_total = cart.get_total_price()
    total_price = clean_number(raw_total)
    try:
        total_price_dec = Decimal(str(total_price))
    except Exception:
        total_price_dec = Decimal('0')

    coupon_discount = Decimal('0')
    coupon_code = request.session.get('coupon_code')

    if coupon_code:
        try:
            coupon = Coupon.objects.get(code__iexact=coupon_code)
            if coupon.is_valid(total_price_dec, user=request.user):
                if coupon.discount_percent:
                    coupon_discount = (total_price_dec * Decimal(coupon.discount_percent)) / Decimal('100')
                elif coupon.discount_amount:
                    coupon_discount = Decimal(str(coupon.discount_amount))
            else:
                del request.session['coupon_code']
                coupon_code = None
        except Coupon.DoesNotExist:
            del request.session['coupon_code']
            coupon_code = None

    cart_qty_map = {}
    for item in cart:
        prod = item.get('product')
        if prod:
            cart_qty_map[prod.id] = cart_qty_map.get(prod.id, 0) + int(item.get('quantity', 0))

    bundle_discount = Decimal('0')
    if cart_qty_map:
        active_bundles = ProductBundle.objects.filter(
            active=True,
            main_product_id__in=cart_qty_map.keys(),
            bundled_product_id__in=cart_qty_map.keys(),
        )
        for b in active_bundles:
            pair_count = min(
                cart_qty_map.get(b.main_product_id, 0),
                cart_qty_map.get(b.bundled_product_id, 0),
            )
            if pair_count > 0:
                b_disc = Decimal(str(getattr(b, 'discount_amount', 0) or 0))
                bundle_discount += b_disc * pair_count

    discount_amount = coupon_discount + bundle_discount
    if discount_amount > total_price_dec:
        discount_amount = total_price_dec

    final_price = max(Decimal('0'), total_price_dec - discount_amount)

    if request.method == 'POST':
        full_name = request.POST.get('full_name', '')
        email = request.POST.get('email', '')
        phone = request.POST.get('phone', '')
        address = request.POST.get('address', '')
        payment_method = request.POST.get('payment_method', 'COD')

        if request.user.is_authenticated:
            profile, _ = UserProfile.objects.get_or_create(user=request.user)
            if phone:
                profile.phone_number = phone
            if address:
                profile.address = address
            profile.save()

        cart_items_snapshot = []
        try:
            with transaction.atomic():
                for item in cart:
                    prod = item.get('product')
                    if not prod:
                        continue
                    qty = int(item.get('quantity', 0))
                    if qty <= 0:
                        continue

                    locked_product = Product.objects.select_for_update().get(id=prod.id)
                    if locked_product.stock < qty:
                        messages.error(
                            request,
                            f"Sản phẩm '{locked_product.name}' không đủ tồn kho (còn {locked_product.stock})."
                        )
                        return redirect('cart_detail')

                    cart_items_snapshot.append((locked_product, qty, clean_number(item['price'])))

                if not cart_items_snapshot:
                    messages.error(request, "Giỏ hàng không có sản phẩm hợp lệ để thanh toán.")
                    return redirect('cart_detail')

                order = Order.objects.create(
                    user=request.user if request.user.is_authenticated else None,
                    full_name=full_name,
                    email=email,
                    phone=phone,
                    address=address,
                    total_price=float(final_price),
                    coupon_code=coupon_code if coupon_code else '',
                    discount_amount=float(discount_amount),
                    payment_method=payment_method,
                    paid=False,
                    status='Pending',
                )

                for locked_product, qty, item_price in cart_items_snapshot:
                    OrderItem.objects.create(
                        order=order,
                        product=locked_product,
                        price=item_price,
                        quantity=qty,
                    )
                    Product.objects.filter(pk=locked_product.pk).update(stock=F('stock') - qty)
        except Product.DoesNotExist:
            messages.error(request, "Một sản phẩm trong giỏ hàng không còn tồn tại.")
            return redirect('cart_detail')

        if coupon_code:
            try:
                coupon = Coupon.objects.get(code__iexact=coupon_code)
                coupon.used_count = F('used_count') + 1
                coupon.save()
            except Coupon.DoesNotExist:
                pass

        try:
            Notification.objects.create(
                title="Có đơn hàng mới!",
                message=f"Đơn hàng #{order.id} từ khách hàng {order.full_name}",
                order_id=order.id
            )

            channel_layer = get_channel_layer()
            async_to_sync(channel_layer.group_send)(
                'admin_notifications',
                {
                    'type': 'send_order_notification',
                    'order_id': order.id,
                    'customer_name': order.full_name,
                    'total_price': "{:,.0f}".format(order.total_price).replace(',', '.'),
                    'message': f'Có đơn hàng mới #{order.id} từ khách hàng {order.full_name}!'
                }
            )
        except Exception as e:
            print("Lỗi tạo thông báo / gửi WebSocket Admin:", e)

        if 'coupon_code' in request.session:
            del request.session['coupon_code']

        method_upper = str(payment_method or '').strip().upper()
        if payment_method in ['BANK_TRANSFER', 'BANK']:
            cart.clear()
            return redirect('payment_gate', order_id=order.id)

        elif method_upper == 'MOMO':
            cart.clear()
            send_order_confirmation_email(request, order)
            return redirect('momo_qr_gate', order_id=order.id)

        elif method_upper == 'ZALOPAY':
            cart.clear()
            send_order_confirmation_email(request, order)
            return redirect('zalopay_qr_gate', order_id=order.id)
        else:
            cart.clear()
            send_order_confirmation_email(request, order)
            messages.success(
                request,
                f'Đặt hàng thành công! Email xác nhận đã gửi tới {order.email}',
            )

            if request.user.is_authenticated:
                return redirect('order_history')
            return redirect('home')

    initial_data = {}
    user_addresses = []
    if request.user.is_authenticated:
        user = request.user
        profile, _ = UserProfile.objects.get_or_create(user=user)

        user_addresses = Address.objects.filter(user=user).order_by('-is_default')
        default_address = user_addresses.filter(is_default=True).first() or user_addresses.first()

        full_name = f"{user.last_name} {user.first_name}".strip() or user.username

        if default_address:
            initial_data = {
                'full_name': default_address.full_name,
                'email': user.email or '',
                'phone': default_address.phone,
                'address': f"{default_address.street_address}, {default_address.district}, {default_address.city}".strip(
                    ', '),
            }
        else:
            initial_data = {
                'full_name': full_name,
                'email': user.email or '',
                'phone': profile.phone_number or '',
                'address': profile.address or '',
            }

    context = {
        'cart': cart,
        'initial_data': initial_data,
        'user_addresses': user_addresses,
        'total_price': total_price_dec,
        'coupon_discount': coupon_discount,
        'bundle_discount': bundle_discount,
        'discount_amount': discount_amount,
        'final_price': final_price,
        'formatted_discount_amount': f"{discount_amount:,.0f}".replace(',', '.'),
        'formatted_final_price': f"{final_price:,.0f}".replace(',', '.'),
    }
    return render(request, 'samstore/checkout.html', context)


def create_online_payment(request, order):
  method = str(order.payment_method).strip().lower()
  amount = int(order.total_price)

  # 1. MOMO
  if method == 'momo':
      try:
          momo = MoMoPay(
              settings.MOMO_PARTNER_CODE,
              settings.MOMO_ACCESS_KEY,
              settings.MOMO_SECRET_KEY,
              settings.MOMO_ENDPOINT,
          )
          return_url = request.build_absolute_uri('/payment-return/')
          ipn_url = request.build_absolute_uri('/momo-ipn/')

          if hasattr(momo, 'create_payment'):
              res = momo.create_payment(
                  order.id,
                  amount,
                  f'Thanh toan don hang {order.id}',
                  return_url,
                  ipn_url,
              )
          else:
              res = momo.get_payment_url(
                  order.id, amount, f'Thanh toan don hang {order.id}', return_url
              )

          print('MoMo Response Debug:', res)

          if isinstance(res, dict):
              return res.get('payUrl') or res.get('deeplink')
          elif isinstance(res, str):
              return res
      except Exception as e:
          print('Lỗi MoMo:', e)

  return None

@login_required(login_url='login')
def order_history(request):
    # Lấy toàn bộ đơn hàng của user (sắp xếp mới nhất lên đầu)
    orders_all = Order.objects.filter(user=request.user).order_by('-id')

    # Quét linh hoạt để tránh lỗi lệch chữ hoa chữ thường khi tính tổng tiền (Giữ nguyên của bạn)
    total_spent = sum(
        (order.get_total_cost() if callable(order.get_total_cost) else order.get_total_cost)
        for order in orders_all if order.status not in ['Canceled', 'cancelled', 'CANCELLED']
    )
    success_orders_count = orders_all.filter(status__in=['Delivered', 'Completed', 'completed', 'delivered']).count()

    # --- THÊM PHẦN PHÂN TRANG (10 ĐƠN / TRANG) ---
    paginator = Paginator(orders_all, 10)
    page_number = request.GET.get('page')
    orders = paginator.get_page(page_number)
    # ---------------------------------------------

    context = {
        'orders': orders,
        'total_spent': total_spent,
        'success_orders_count': success_orders_count,
    }
    return render(request, 'samstore/order_history.html', context)


# ==========================================
# 5. CÁC HÀM DANH MỤC KHÁC
# ==========================================

def category_samsung(request):
    current_series = request.GET.get('series')
    selected_ram = request.GET.get('ram')
    selected_rom = request.GET.get('rom')
    price_range = request.GET.get('price')

    products = Product.objects.filter(
        Q(category__slug='samsung-galaxy') | Q(category__name__icontains='Samsung Galaxy'))

    if current_series:
        if current_series == 'Z':
            products = products.filter(
                Q(name__icontains='Z Fold') | Q(name__icontains='Z Flip') | Q(name__icontains=' Z '))
        elif current_series == 'S':
            products = products.filter(Q(name__icontains=' Galaxy S') | Q(name__icontains=' S2')).exclude(
                name__icontains='Z')
        elif current_series == 'A':
            products = products.filter(name__icontains=' Galaxy A').exclude(name__icontains='Z')

    if selected_ram:
        products = products.filter(
            specifications__name='RAM',
            specifications__value__iexact=selected_ram.strip()
        )

    if selected_rom:
        products = products.filter(
            specifications__name='ROM',
            specifications__value__iexact=selected_rom.strip()
        )

    if price_range:
        if price_range == 'duoi-10tr':
            products = products.filter(price__lt=10000000)
        elif price_range == '10tr-20tr':
            products = products.filter(price__gte=10000000, price__lte=20000000)
        elif price_range == '20tr-30tr':
            products = products.filter(price__gte=20000000, price__lte=30000000)
        elif price_range == 'tren-30tr':
            products = products.filter(price__gt=30000000)

    products = products.distinct().order_by('-created_at')

    all_rams = ['4GB', '6GB', '8GB', '12GB', '16GB', '24GB']
    all_roms = ['64GB', '128GB', '256GB', '512GB', '1TB']

    context = {
        'galaxy_products': products,
        'selected_ram': selected_ram,
        'selected_rom': selected_rom,
        'price_range': price_range,
        'current_series': current_series,
        'is_filtering': bool(selected_ram or selected_rom or price_range),
        'all_rams': all_rams,
        'all_roms': all_roms,
    }
    return render(request, 'samstore/category_samsung.html', context)


def category_watch(request):
    category = Category.objects.filter(
        Q(slug__icontains='watch') | Q(slug__icontains='dong-ho') | Q(name__icontains='Watch') | Q(
            name__icontains='Đồng hồ')
    ).first()

    watch_products = Product.objects.filter(category=category) if category else Product.objects.all()

    current_series = request.GET.get('series')
    selected_size = request.GET.get('size')
    selected_connect = request.GET.get('connect')
    price_range = request.GET.get('price')

    if current_series:
        if current_series == 'watch8':
            watch_products = watch_products.filter(
                Q(name__icontains='Watch 8') | Q(name__icontains='Watch8') | Q(name__icontains='Ultra'))
        elif current_series == 'watch7':
            watch_products = watch_products.filter(Q(name__icontains='Watch 7') | Q(name__icontains='Watch7'))
        elif current_series == 'watch6':
            watch_products = watch_products.filter(Q(name__icontains='Watch 6') | Q(name__icontains='Watch6')).exclude(
                name__icontains='Ultra')
        elif current_series == 'fit':
            watch_products = watch_products.filter(name__icontains='Fit')

    if selected_size:
        watch_products = watch_products.filter(specifications__value__iexact=selected_size.strip())

    if selected_connect:

        watch_products = watch_products.filter(specifications__value__icontains=selected_connect.strip())

    if price_range:
        if price_range == 'duoi-5tr':
            watch_products = watch_products.filter(price__lt=5000000)
        elif price_range == '5tr-10tr':
            watch_products = watch_products.filter(price__gte=5000000, price__lte=10000000)
        elif price_range == 'tren-10tr':
            watch_products = watch_products.filter(price__gt=10000000)

    watch_products = watch_products.distinct().order_by('-id')

    context = {
        'watch_products': watch_products,
        'current_series': current_series,
        'selected_size': selected_size,
        'selected_connect': selected_connect,
        'price_range': price_range,
    }
    return render(request, 'samstore/category_watch.html', context)


def category_tab(request):
    current_series = request.GET.get('series')
    selected_ram = request.GET.get('ram')
    selected_rom = request.GET.get('rom')
    price_range = request.GET.get('price')

    tab_products = Product.objects.filter(Q(category__slug='galaxy-tab') | Q(category__name__icontains='Galaxy Tab'))

    if selected_ram:
        ram_product_ids = Product.objects.filter(
            specifications__name='RAM',
            specifications__value__iexact=selected_ram.strip()
        ).values_list('id', flat=True)
        tab_products = tab_products.filter(id__in=ram_product_ids)

    if selected_rom:
        rom_product_ids = Product.objects.filter(
            specifications__name='ROM',
            specifications__value__iexact=selected_rom.strip()
        ).values_list('id', flat=True)
        tab_products = tab_products.filter(id__in=rom_product_ids)

    if price_range:
        if price_range == 'duoi-10tr':
            tab_products = tab_products.filter(price__lt=10000000)
        elif price_range == '10tr-20tr':
            tab_products = tab_products.filter(price__gte=10000000, price__lte=20000000)
        elif price_range == 'tren-20tr':
            tab_products = tab_products.filter(price__gt=20000000)

    if current_series:
        if current_series == 'tab-s':
            tab_products = tab_products.filter(name__icontains='Tab S').exclude(name__icontains='Tab A')
        elif current_series == 'tab-a':
            tab_products = tab_products.filter(name__icontains='Tab A').exclude(name__icontains='Tab S')
    else:
        tab_products = tab_products.filter(Q(name__icontains='Tab S') | Q(name__icontains='Tab A'))

    tab_products = tab_products.distinct().order_by('-created_at')

    all_rams = ['4GB', '6GB', '8GB', '12GB', '16GB', '24GB']
    all_roms = ['64GB', '128GB', '256GB', '512GB', '1TB']

    context = {
        'tab_products': tab_products,
        'current_series': current_series,
        'price_range': price_range,
        'selected_ram': selected_ram,
        'selected_rom': selected_rom,
        'is_filtering': bool(selected_ram or selected_rom or price_range),
        'all_rams': all_rams,
        'all_roms': all_roms,
    }
    return render(request, 'samstore/category_tab.html', context)


def category_buds(request):
    category = Category.objects.filter(
        Q(slug__icontains='buds') | Q(slug__icontains='tai-nghe') | Q(name__icontains='Buds') | Q(
            name__icontains='Tai nghe')
    ).first()

    buds_products = Product.objects.filter(category=category) if category else Product.objects.all()

    current_series = request.GET.get('series')
    selected_noise = request.GET.get('noise')
    price_range = request.GET.get('price')

    if current_series:
        if current_series == 'pro':
            buds_products = buds_products.filter(name__icontains='Pro')
        elif current_series == 'core':
            buds_products = buds_products.filter(name__icontains='Core')
        elif current_series == 'tieu-chuan':
            buds_products = buds_products.exclude(name__icontains='Pro').exclude(name__icontains='Core')

    if selected_noise == 'anc':
        buds_products = buds_products.filter(
            Q(name__icontains='Pro') | Q(name__icontains='Buds3') | Q(name__icontains='FE'))

    if price_range:
        if price_range == 'duoi-1tr':
            buds_products = buds_products.filter(price__lt=1000000)
        elif price_range == '1tr-2tr':
            buds_products = buds_products.filter(price__gte=1000000, price__lte=2000000)
        elif price_range == 'tren-2tr':
            buds_products = buds_products.filter(price__gt=2000000)

    buds_products = buds_products.order_by('-id')

    context = {
        'buds_products': buds_products,
        'current_series': current_series,
        'selected_noise': selected_noise,
        'price_range': price_range,
    }
    return render(request, 'samstore/category_buds.html', context)


def category_accessories(request):
    current_series = request.GET.get('type')
    price_range = request.GET.get('price')

    phu_kien_products = Product.objects.filter(
        Q(category__slug='phu-kien') | Q(category__slug='accessories') | Q(category__name__icontains='Phụ kiện'))

    if current_series:
        if current_series in ['sac-cap', 'Cu_Sac', 'Cap_Sac']:
            phu_kien_products = phu_kien_products.filter(
                Q(name__icontains='Củ sạc') | Q(name__icontains='Đế sạc') | Q(name__icontains='Sạc nhanh') | Q(
                    name__icontains='Cáp') | Q(name__icontains='Dây')
            ).exclude(Q(name__icontains='Watch') | Q(name__icontains='Buds') | Q(name__icontains='Dây đeo'))
        elif current_series in ['Op_Lung', 'op-lung-bao-da']:
            phu_kien_products = phu_kien_products.filter(Q(name__icontains='Ốp') | Q(name__icontains='Bao da'))
        elif current_series in ['Du_Phong', 'sac-du-phong']:
            phu_kien_products = phu_kien_products.filter(name__icontains='Dự phòng')
        elif current_series in ['Bao_Ve_Man_Hinh', 'bao-ve-man-hinh']:
            phu_kien_products = phu_kien_products.filter(
                Q(name__icontains='Kính cường lực') | Q(name__icontains='Dán màn hình') | Q(name__icontains='Bảo vệ'))
        elif current_series in ['Phu_Kien_Buds', 'phu-kien-buds']:
            phu_kien_products = phu_kien_products.filter(name__icontains='Buds')
        elif current_series in ['Phu_Kien_Watch', 'phu-kien-watch']:
            phu_kien_products = phu_kien_products.filter(name__icontains='Watch')
        elif current_series in ['Thiet_Bi_Dinh_Vi', 'thiet-bi-dinh-vi']:
            phu_kien_products = phu_kien_products.filter(Q(name__icontains='SmartTag') | Q(name__icontains='Định vị'))

    if price_range:
        if price_range == 'duoi-300k':
            phu_kien_products = phu_kien_products.filter(price__lt=300000)
        elif price_range == '300k-700k':
            phu_kien_products = phu_kien_products.filter(price__gte=300000, price__lte=700000)
        elif price_range == 'tren-700k':
            phu_kien_products = phu_kien_products.filter(price__gt=700000)

    context = {
        'phu_kien_products': phu_kien_products.distinct().order_by('-created_at'),
        'current_series': current_series,
        'price_range': price_range,
        'is_filtering': bool(price_range)
    }
    return render(request, 'samstore/category_accessories.html', context)


def services(request):
    current_type = request.GET.get('type') or request.GET.get('type_service')
    price_range = request.GET.get('price')

    service_products = Product.objects.filter(category__name__icontains='Dịch vụ')

    if current_type and current_type != 'all':
        if current_type in ['sim', 'sim-the']:
            service_products = service_products.filter(Q(name__icontains='Sim') | Q(name__icontains='Thẻ'))
        elif current_type in ['office', 'microsoft-office']:
            service_products = service_products.filter(Q(name__icontains='Office') | Q(name__icontains='365'))
        elif current_type in ['care', 'samsung-care-plus']:
            service_products = service_products.filter(
                Q(name__icontains='Care') | Q(name__icontains='Bảo hành') | Q(name__icontains='Care+'))

    if price_range:
        if price_range == 'duoi-500k':
            service_products = service_products.filter(price__lt=500000)
        elif price_range == 'tren-500k':
            service_products = service_products.filter(price__gt=500000)

    context = {
        'service_products': service_products.distinct().order_by('-created_at'),
        'current_type': current_type,
        'price_range': price_range,
    }
    return render(request, 'samstore/services.html', context)


# ==========================================
# 6. THU CŨ ĐỔI MỚI & API SHIP
# ==========================================

def trade_in_view(request):
    devices = TradeInDevice.objects.all()
    if request.method == 'POST':
        device_id = request.POST.get('device')
        condition = request.POST.get('condition')
        est_price = request.POST.get('est_price')
        name = request.POST.get('name')
        phone = request.POST.get('phone')

        TradeInRequest.objects.create(
            device_id=device_id, condition=condition,
            estimated_price=est_price, cust_name=name, cust_phone=phone
        )
        messages.success(request, "Gửi yêu cầu thành công! Samstore sẽ liên hệ bạn sớm.")
        return redirect('home')

    return render(request, 'samstore/trade_in.html', {'devices': devices})


def get_shipping_fee(request):
    province = request.GET.get('province')
    fee = 25000 if province in ['Hà Nội', 'Hồ Chí Minh'] else 45000
    return JsonResponse({'fee': fee})


# ==========================================
# 7. TRANG QUẢN TRỊ DASHBOARD (CUSTOM)
# ==========================================

@staff_member_required
@otp_required
def custom_admin_dashboard(request):
    # 🔥 THÊM: Lấy hoặc khởi tạo cấu hình ngưỡng tồn kho từ Database
    setting = StoreSetting.get_setting()

    # 🔥 THÊM: Xử lý khi Admin bấm nút "Lưu" thay đổi ngưỡng tồn kho
    if request.method == 'POST' and 'update_threshold' in request.POST:
        try:
            new_threshold = int(request.POST.get('low_stock_threshold', 5))
            setting.low_stock_threshold = new_threshold
            setting.save()
            messages.success(request, f"Đã cập nhật ngưỡng cảnh báo tồn kho thành công (≤ {new_threshold})!")
        except ValueError:
            messages.error(request, "Giá trị ngưỡng tồn kho không hợp lệ!")
        return redirect('custom_admin_dashboard')

    low_stock_threshold = setting.low_stock_threshold

    # 🔥 THÊM: Lấy dữ liệu thông báo đơn hàng cho icon chuông kiểu Facebook
    admin_notifications = Notification.objects.all().order_by('-id')[:20]
    unread_notif_count = Notification.objects.filter(is_read=False).count()

    # 1. Top sản phẩm xem nhiều nhất (dựa trên field view_count trong model Product)
    top_viewed_products = Product.objects.all().order_by('-view_count')[:5]

    # 🚀 Thống kê sản phẩm sắp hết hàng (dùng ngưỡng động thay vì fix cứng số 5)
    low_stock_products = Product.objects.filter(stock__lte=low_stock_threshold).order_by('stock')
    low_stock_count = low_stock_products.count()

    # 2. Lấy tham số lọc từ URL query (GET)
    filter_type = request.GET.get('filter_type', 'all')
    dash_year = request.GET.get('dash_year', '')
    dash_month = request.GET.get('dash_month', '')
    dash_quarter = request.GET.get('dash_quarter', '')
    start_date = request.GET.get('start_date', '')
    end_date = request.GET.get('end_date', '')
    status_filter = request.GET.get('status', 'all')
    search_query = request.GET.get('q', '').strip()

    # 3. Khởi tạo QuerySet lọc đơn hàng
    orders_query = Order.objects.all()

    if search_query:
        clean_q = search_query.lstrip('#').strip()
        if clean_q.isdigit():
            orders_query = orders_query.filter(id=int(clean_q))
        else:
            orders_query = orders_query.filter(
                Q(full_name__icontains=clean_q) |
                Q(phone__icontains=clean_q) |
                Q(email__icontains=clean_q)
            )

    # Lọc theo Năm nếu người dùng chọn
    if dash_year:
        orders_query = orders_query.filter(created_at__year=dash_year)

    # Lọc thời gian theo Ngày / Tháng / Quý
    if filter_type == 'day' and start_date and end_date:
        orders_query = orders_query.filter(created_at__date__gte=start_date, created_at__date__lte=end_date)
    elif filter_type == 'month' and dash_month:
        orders_query = orders_query.filter(created_at__month=dash_month)
    elif filter_type == 'quarter' and dash_quarter:
        q_val = int(dash_quarter)
        months = range((q_val - 1) * 3 + 1, q_val * 3 + 1)
        orders_query = orders_query.filter(created_at__month__in=months)

    # 4. Tính toán số liệu thống kê đơn hàng & doanh thu
    completed_statuses = ['completed', 'Completed', 'Delivered', 'delivered']
    cancelled_statuses = ['cancelled', 'Canceled', 'Cancelled', 'canceled']
    pending_statuses = ['pending', 'Pending']

    tong_don_hang = orders_query.count()
    da_xac_nhan_count = orders_query.filter(status__in=completed_statuses).count()
    da_huy_count = orders_query.filter(status__in=cancelled_statuses).count()
    chua_xu_ly = orders_query.filter(status__in=pending_statuses).count()

    # Tính tỉ lệ hủy đơn (%)
    cancelled_rate = round((da_huy_count / tong_don_hang * 100), 1) if tong_don_hang > 0 else 0

    # Đếm tổng tài khoản User trong hệ thống
    User = get_user_model()
    total_users = User.objects.filter(is_superuser=False).count()

    # Tính tổng doanh thu từ các đơn đã hoàn thành/giao hàng thành công
    completed_orders = orders_query.filter(status__in=completed_statuses)
    tong_doanh_thu = OrderItem.objects.filter(order__in=completed_orders).aggregate(
        total=Sum(F('price') * F('quantity'))
    )['total'] or 0

    # 5. Phân trang danh sách đơn hàng mới nhất (Mới nhất xếp trước)
    recent_orders_qs = orders_query.order_by('-id')

    if status_filter == 'pending':
        recent_orders_qs = recent_orders_qs.filter(status__in=pending_statuses)
    elif status_filter == 'completed':
        recent_orders_qs = recent_orders_qs.filter(status__in=completed_statuses)
    elif status_filter == 'canceled':
        recent_orders_qs = recent_orders_qs.filter(status__in=cancelled_statuses)

    paginator = Paginator(recent_orders_qs, 10)
    page_number = request.GET.get('page', 1)
    recent_orders = paginator.get_page(page_number)

    # 6. Chuẩn bị dữ liệu vẽ Biểu đồ Top sản phẩm & Tỷ lệ đơn hàng
    top_products = OrderItem.objects.filter(order__in=completed_orders) \
                       .values('product__name') \
                       .annotate(total_qty=Sum('quantity')) \
                       .order_by('-total_qty')[:5]

    product_names = [item['product__name'] for item in top_products]
    product_counts = [item['total_qty'] or 0 for item in top_products]

    status_chart_data = orders_query.values('status').annotate(count=Count('id'))
    status_labels = [item['status'].capitalize() for item in status_chart_data if item['status']]
    status_data = [item['count'] for item in status_chart_data if item['status']]

    # 7. LOGIC DỮ LIỆU CHO 2 BIỂU ĐỒ MỚI (XU HƯỚNG THỜI GIAN)
    if filter_type == 'day' and start_date and end_date:
        order_trunc = TruncDay('created_at')
        item_trunc = TruncDay('order__created_at')
        label_fmt = "%d/%m/%Y"
    else:
        order_trunc = TruncMonth('created_at')
        item_trunc = TruncMonth('order__created_at')
        label_fmt = "Tháng %m/%Y"

    period_stats = orders_query.annotate(period=order_trunc) \
        .values('period') \
        .annotate(
        total_orders=Count('id'),
        pending_count=Count('id', filter=Q(status__in=pending_statuses)),
        completed_count=Count('id', filter=Q(status__in=completed_statuses)),
        canceled_count=Count('id', filter=Q(status__in=cancelled_statuses)),
    ) \
        .order_by('period')

    revenue_by_period = OrderItem.objects.filter(order__in=completed_orders) \
        .annotate(period=item_trunc) \
        .values('period') \
        .annotate(total_rev=Sum(F('price') * F('quantity')))

    rev_dict = {item['period']: int(item['total_rev'] or 0) for item in revenue_by_period if item['period']}

    time_labels = []
    revenue_data = []
    order_count_data = []
    pending_by_time = []
    completed_by_time = []
    canceled_by_time = []

    for stat in period_stats:
        p = stat['period']
        if not p:
            continue
        time_labels.append(p.strftime(label_fmt))
        order_count_data.append(stat['total_orders'])
        pending_by_time.append(stat['pending_count'])
        completed_by_time.append(stat['completed_count'])
        canceled_by_time.append(stat['canceled_count'])
        revenue_data.append(rev_dict.get(p, 0))

    # 8. Đóng gói Context truyền sang Template HTML
    context = {
        'top_viewed_products': top_viewed_products,
        'low_stock_products': low_stock_products,
        'low_stock_count': low_stock_count,
        'low_stock_threshold': low_stock_threshold,
        'admin_notifications': admin_notifications,
        'unread_notif_count': unread_notif_count,
        'tong_doanh_thu': tong_doanh_thu,
        'tong_don_hang': tong_don_hang,
        'da_xac_nhan_count': da_xac_nhan_count,
        'da_huy_count': da_huy_count,
        'chua_xu_ly': chua_xu_ly,
        'cancelled_rate': cancelled_rate,
        'total_users': total_users,
        'recent_orders': recent_orders,
        'search_query': search_query,
        'product_names': json.dumps(product_names),
        'product_counts': json.dumps(product_counts),
        'status_labels': json.dumps(status_labels),
        'status_data': json.dumps(status_data),
        'filter_type': filter_type,
        'status_filter': status_filter,
        'time_labels_json': json.dumps(time_labels),
        'revenue_data_json': json.dumps(revenue_data),
        'order_count_data_json': json.dumps(order_count_data),
        'pending_by_time_json': json.dumps(pending_by_time),
        'completed_by_time_json': json.dumps(completed_by_time),
        'canceled_by_time_json': json.dumps(canceled_by_time),
    }

    return render(request, 'samstore/dashboard.html', context)


def order_create(request):
    cart = Cart(request)
    if request.method == 'POST':
        form = OrderCreateForm(request.POST)
        if form.is_valid():
            order = form.save(commit=False)
            if request.user.is_authenticated:
                order.user = request.user
            order.total_price = cart.get_total_price()
            order.save()

            for item in cart:
                product = item['product']
                quantity = int(item['quantity'])

                OrderItem.objects.create(
                    order=order,
                    product=product,
                    price=item['price'],
                    quantity=quantity
                )

                # 🚀 TỰ ĐỘNG TRỪ TỒN KHO KHI ĐẶT HÀNG THÀNH CÔNG
                if product.stock >= quantity:
                    product.stock -= quantity
                else:
                    product.stock = 0
                product.save()

            cart.clear()

            # 🚀 TẠO LỊCH SỬ THÔNG BÁO CHO ADMIN & BẮN TÍN HIỆU WEBSOCKET
            try:
                Notification.objects.create(
                    title="Có đơn hàng mới!",
                    message=f"Đơn hàng #{order.id} từ khách hàng {order.full_name}",
                    order_id=order.id
                )

                channel_layer = get_channel_layer()
                async_to_sync(channel_layer.group_send)(
                    'admin_notifications',
                    {
                        'type': 'send_order_notification',
                        'order_id': order.id,
                        'customer_name': order.full_name,
                        'total_price': "{:,.0f}".format(order.total_price).replace(',', '.'),
                        'message': f'Có đơn hàng mới #{order.id} từ khách hàng {order.full_name}!'
                    }
                )
            except Exception as e:
                print("Lỗi tạo thông báo / gửi WebSocket Admin:", e)

            cart.clear()

            if order.payment_method == 'COD':
                return render(request, 'samstore/order_created.html', {'order': order})
            else:
                return redirect('payment_gate', order_id=order.id)
    else:
        form = OrderCreateForm()
    return render(request, 'samstore/checkout.html', {'cart': cart, 'form': form})


def payment_gate(request, order_id):
    order = get_object_or_404(Order, id=order_id)

    try:
        raw_price = float(order.total_price)
        if 0 < raw_price < 1000:
            amount = int(raw_price * 1000)
        else:
            amount = int(raw_price)
    except (ValueError, TypeError):
        amount = 0

    add_info = f"SEVQR{order.id}"
    BANK_ID = "vietinbank"
    ACCOUNT_NO = "101870735303"
    ACCOUNT_NAME = "NGUYEN VU HOANG"

    qr_url = f"https://qr.sepay.vn/img?bank={BANK_ID}&acc={ACCOUNT_NO}&template=compact&amount={amount}&des={add_info}&accountName={ACCOUNT_NAME}"
    remaining_seconds = _get_retry_remaining_seconds(order)

    return render(request, 'samstore/payment_gate.html', {
        'order': order,
        'qr_url': qr_url,
        'amount': amount,
        'remaining_seconds': remaining_seconds,
    })


# 4. Webhook nhận tin từ SePay bắn về ngrok
@csrf_exempt  # BẮT BỘC CÓ DÒNG NÀY ĐỂ TRÁNH LỖI 400 CSRF
def payment_webhook(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body.decode('utf-8'))

            print("\n================ SEPAY WEBHOOK DATA ================")
            print(data)

            content = str(data.get('content', ''))
            code = str(data.get('code', ''))
            full_text = f"{content} {code}".upper()

            # Trích xuất mã đơn dạng SEVQR27
            match = re.search(r'SEVQR(\d+)', full_text)
            if match:
                order_id = int(match.group(1))
                try:
                    order = Order.objects.get(id=order_id)
                    order.paid = True
                    order.status = "Processing"
                    order.save()
                    send_order_confirmation_email(request, order)
                    print(f"✅ ĐÃ CẬP NHẬT THÀNH CÔNG ĐƠN HÀNG #{order_id} SANG PAID=TRUE!")
                    return JsonResponse({'status': 'success'}, status=200)
                except Order.DoesNotExist:
                    print(f"❌ Không tìm thấy đơn hàng #{order_id} trong DB")
                    return JsonResponse({'status': 'order_not_found'}, status=200)

            return JsonResponse({'status': 'no_order_code_found'}, status=200)

        except Exception as e:
            print(f"❌ Lỗi đọc dữ liệu Webhook: {e}")
            # Trả về status 200 để SePay biết request đã tới server thành công
            return JsonResponse({'status': 'error', 'message': str(e)}, status=200)

    return JsonResponse({'status': 'invalid_method'}, status=405)

@staff_member_required
@require_POST  # Chỉ cho phép phương thức POST gọi hàm này
@otp_required
def admin_update_order(request, order_id):
    order = get_object_or_404(Order, id=order_id)

    # 1. Chặn sửa nếu đơn đã hoàn thành/giao thành công
    if order.status and order.status.lower() in ['completed', 'delivered']:
        messages.error(request, f"Đơn hàng #{order.id} đã hoàn thành hoặc đã giao, không thể chỉnh sửa!")
        return redirect('custom_admin_dashboard')

    old_status = order.status
    new_status = request.POST.get('status')

    # 2. Tấm phên chắn lỗi IntegrityError (Null/Blank)
    if not new_status or not new_status.strip():
        messages.warning(request, f"Vui lòng chọn trạng thái hợp lệ cho đơn hàng #{order.id}!")
        return redirect('custom_admin_dashboard')

    # 3. Cập nhật dữ liệu
    is_changed = False

    if old_status != new_status:
        order.status = new_status
        is_changed = True

        # 🔥 TỰ ĐỘNG CẬP NHẬT FIELD 'PAID' THEO TRẠNG THÁI ĐƠN
        if new_status == 'Delivered':
            order.paid = True
        elif new_status == 'Canceled':
            order.paid = False

    # (Tùy chọn) Bắt thêm giá trị 'paid' nếu form HTML có gửi nút toggle/checkbox thanh toán thủ công
    if 'paid' in request.POST:
        new_paid_val = request.POST.get('paid') in ['true', 'True', '1', 'on']
        if order.paid != new_paid_val:
            order.paid = new_paid_val
            is_changed = True

    # 4. Lưu Database và trả thông báo
    if is_changed:
        order.save()
        if new_status == 'Canceled' and old_status != 'Canceled':
            restore_order_stock(order.id)
        messages.success(
            request,
            f"Đã cập nhật đơn hàng #{order.id} thành công! (Trạng thái: [{order.get_status_display()}], Thanh toán: [{'Đã thanh toán' if order.paid else 'Chưa thanh toán'}])"
        )
    else:
        messages.info(request, f"Không có thay đổi nào cho đơn hàng #{order.id}.")

    return redirect('custom_admin_dashboard')

# 3. API Polling cho JS gọi ngầm mỗi 3s
def check_order_status(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    return JsonResponse({'paid': order.paid, 'status': order.status})

def news_list(request):
    categories = ArticleCategory.objects.all()
    featured_article = Article.objects.filter(is_featured=True).first()

    articles = Article.objects.all()
    if featured_article:
        articles = articles.exclude(id=featured_article.id)

    category_slug = request.GET.get('category')
    current_category = None
    if category_slug:
        current_category = get_object_or_404(ArticleCategory, slug=category_slug)
        articles = articles.filter(category=current_category)

    context = {
        'categories': categories,
        'featured_article': featured_article,
        'articles': articles,
        'current_category': current_category,
    }
    return render(request, 'samstore/news_list.html', context)


def news_detail(request, slug):
    article = get_object_or_404(Article, slug=slug)
    article.views += 1
    article.save()
    return render(request, 'samstore/news_detail.html', {'article': article})


def send_order_confirmation_email(request, order):
    """Gửi email HTML xác nhận đơn hàng kèm Danh sách món & Hyperlink tự động mở chi tiết đơn"""
    if not order.email:
        return

    try:
        # 1. Tạo URL link trực tiếp tới đúng mã đơn trên trang Lịch sử (Ví dụ: .../history/#order-29)
        base_history_url = request.build_absolute_uri(reverse('order_history'))
        history_url = f'{base_history_url}#order-{order.id}'

        subject = f'[SamStore] Xác nhận đơn hàng #{order.id} thành công'

        # 2. Lấy danh sách sản phẩm trong đơn hàng
        # (Lưu ý: dùng order.items.all hoặc order.orderitem_set.all tùy thuộc vào related_name trong model của bạn)
        order_items = getattr(
            order,
            'items',
            getattr(order, 'orderitem_set', None),
        ).all()

        items_html = ''
        for item in order_items:
            item_price = f'{int(item.price):,}'.replace(',', '.')
            item_total = f'{int(item.price * item.quantity):,}'.replace(
                ',', '.'
            )
            items_html += f"""
            <tr style="border-bottom: 1px dashed #eee;">
                <td style="padding: 10px 0;">
                    <strong style="color: #333;">{item.product.name}</strong><br>
                    <small style="color: #666;">Số lượng: {item.quantity} × {item_price} VNĐ</small>
                </td>
                <td style="padding: 10px 0; text-align: right; font-weight: bold; color: #1D398D;">
                    {item_total} VNĐ
                </td>
            </tr>
            """

        formatted_total = f'{int(order.total_price):,}'.replace(',', '.')

        # 3. Nội dung HTML Email
        html_content = f"""
        <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e0e0e0; border-radius: 10px; background-color: #ffffff;">
            <div style="text-align: center; padding-bottom: 15px; border-bottom: 2px solid #1D398D;">
                <h2 style="color: #1D398D; margin: 0; font-size: 20px;">CẢM ƠN BẠN ĐÃ ĐẶT HÀNG TẠI SAMSTORE!</h2>
            </div>

            <div style="padding: 20px 0;">
                <p>Xin chào <strong>{order.full_name}</strong>,</p>
                <p>Đơn hàng của bạn đã được ghi nhận thành công trên hệ thống. Chi tiết đơn hàng như sau:</p>

                <div style="background-color: #f4f6fb; padding: 15px; border-radius: 8px; text-align: center; margin: 15px 0; border: 1px dashed #1D398D;">
                    <span style="font-size: 13px; color: #555;">Mã đơn hàng của bạn:</span><br>
                    <a href="{history_url}" style="font-size: 26px; font-weight: bold; color: #1D398D; text-decoration: underline; display: inline-block; margin-top: 5px;">
                        #{order.id}
                    </a>
                    <p style="font-size: 12px; color: #666; margin-top: 8px; margin-bottom: 0;">
                        👉 <i>(Bấm vào mã đơn <strong>#{order.id}</strong> để xem chi tiết trên Website)</i>
                    </p>
                </div>

                <!-- BẢNG DANH SÁCH MÓN HÀNG -->
                <h4 style="color: #1D398D; border-bottom: 2px solid #1D398D; padding-bottom: 5px; margin-top: 20px; margin-bottom: 10px;">📦 Danh sách món hàng</h4>
                <table style="width: 100%; border-collapse: collapse; font-size: 14px; margin-bottom: 20px;">
                    {items_html}
                </table>

                <!-- BẢNG THÔNG TIN GIAO HÀNG & TỔNG TIỀN -->
                <table style="width: 100%; border-collapse: collapse; font-size: 14px; background-color: #fafafa; border-radius: 6px;">
                    <tr style="border-bottom: 1px solid #eee;">
                        <td style="padding: 10px; color: #555;"><strong>Hình thức thanh toán:</strong></td>
                        <td style="padding: 10px; text-align: right;">{order.get_payment_method_display()}</td>
                    </tr>
                    <tr style="border-bottom: 1px solid #eee;">
                        <td style="padding: 10px; color: #555;"><strong>Số điện thoại:</strong></td>
                        <td style="padding: 10px; text-align: right;">{order.phone}</td>
                    </tr>
                    <tr style="border-bottom: 1px solid #eee;">
                        <td style="padding: 10px; color: #555;"><strong>Địa chỉ giao hàng:</strong></td>
                        <td style="padding: 10px; text-align: right;">{order.address}</td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 10px; color: #1D398D; font-size: 15px;"><strong>Tổng thanh toán:</strong></td>
                        <td style="padding: 12px 10px; text-align: right; color: #d9534f; font-size: 18px; font-weight: bold;">{formatted_total} VNĐ</td>
                    </tr>
                </table>
            </div>

            <div style="text-align: center; margin-top: 15px; padding-top: 15px; border-top: 1px solid #eee;">
                <a href="{history_url}" style="background-color: #1D398D; color: #ffffff; padding: 12px 25px; text-decoration: none; border-radius: 6px; font-weight: bold; display: inline-block;">
                    🔍 XEM LỊCH SỬ ĐƠN HÀNG
                </a>
            </div>
        </div>
        """

        text_content = f'Cảm ơn {order.full_name}! Mã đơn của bạn là #{order.id}. Tổng tiền: {formatted_total} VNĐ. Xem chi tiết tại: {history_url}'

        sender = getattr(
            settings, 'DEFAULT_FROM_EMAIL', 'SamStore <noreply@samstore.com>'
        )
        msg = EmailMultiAlternatives(
            subject, text_content, sender, [order.email]
        )
        msg.attach_alternative(html_content, 'text/html')
        msg.send(fail_silently=False)

    except Exception as e:
        print(f'❌ Lỗi gửi email xác nhận: {e}')


def register_user(request):
    if request.method == 'POST':
        # Sử dụng CustomRegisterForm thay vì UserCreationForm
        form = CustomRegisterForm(request.POST)
        if form.is_valid():
            form.save()  # Dòng này sẽ tự động lưu cả username, password và EMAIL vào database
            return redirect('login')
    else:
        form = CustomRegisterForm()

    return render(request, 'samstore/register.html', {'form': form})

@staff_member_required
@otp_required
def export_revenue_excel(request):
    """Xuất file Excel báo cáo doanh thu trình sếp chuẩn định dạng"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Doanh Thu SamStore"
    ws.views.sheetView[0].showGridLines = True  # Hiển thị đường lưới ô Excel

    # --- ĐỊNH DẠNG FONTS & MÀU SẮC BAN GIÁM ĐỐC / SẾP ĐỀU THÍCH ---
    font_company = Font(name="Calibri", size=11, bold=True, color="1D398D")
    font_title = Font(name="Calibri", size=16, bold=True, color="1D398D")
    font_sub = Font(name="Calibri", size=11, italic=True)
    font_header = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    font_bold = Font(name="Calibri", size=11, bold=True)

    fill_header = PatternFill(start_color="1D398D", end_color="1D398D", fill_type="solid")
    fill_total = PatternFill(start_color="E8EEFF", end_color="E8EEFF", fill_type="solid")

    thin_border = Border(
        left=Side(style='thin', color='D9D9D9'),
        right=Side(style='thin', color='D9D9D9'),
        top=Side(style='thin', color='D9D9D9'),
        bottom=Side(style='thin', color='D9D9D9')
    )

    # 1. THÔNG TIN CÔNG TY / THƯƠNG HIỆU
    ws['A1'] = "CÔNG TY TNHH SAMSTORE VIỆT NAM"
    ws['A1'].font = font_company
    ws['A2'] = "Địa chỉ: Tân Kỳ Tân Quý, P. Bình Hưng Hòa, Q. Bình Tân, TP. Hồ Chí Minh"
    ws['A3'] = "Website: samstore.vn | Hotline: 0900-123-456"

    # 2. TIÊU ĐỀ BÁO CÁO
    ws.merge_cells('A5:G5')
    ws['A5'] = "BÁO CÁO DOANH THU BÁN HÀNG"
    ws['A5'].font = font_title
    ws['A5'].alignment = Alignment(horizontal='center', vertical='center')

    now = timezone.now()

    # 3. LỌC DỮ LIỆU ĐỒNG BỘ CHUẨN XÁC VỚI CUSTOM_ADMIN_DASHBOARD
    completed_statuses = ['completed', 'Completed', 'Delivered', 'delivered']
    orders = Order.objects.filter(status__in=completed_statuses).prefetch_related('items').order_by('-created_at')

    # Hỗ trợ nhận diện các dạng tên tham số từ URL
    filter_type = request.GET.get('filter_type', 'all')
    dash_year = request.GET.get('dash_year') or request.GET.get('selected_year')
    dash_month = request.GET.get('dash_month') or request.GET.get('selected_month')
    dash_quarter = request.GET.get('dash_quarter') or request.GET.get('selected_quarter')
    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')

    # Lọc Năm
    if dash_year:
        orders = orders.filter(created_at__year=dash_year)

    # Lọc Ngày / Tháng / Quý
    if (filter_type in ['day', 'custom']) and start_date and end_date:
        orders = orders.filter(created_at__date__gte=start_date, created_at__date__lte=end_date)
    elif filter_type == 'month' and dash_month:
        orders = orders.filter(created_at__month=dash_month)
    elif filter_type == 'quarter' and dash_quarter:
        try:
            q_val = int(dash_quarter)
            months = range((q_val - 1) * 3 + 1, q_val * 3 + 1)
            orders = orders.filter(created_at__month__in=months)
        except ValueError:
            pass

    # Tiêu đề phụ hiển thị mốc thời gian xuất file cực kỳ chuyên nghiệp
    sub_title = "Thời gian xuất: Tất cả"
    if (filter_type in ['day', 'custom']) and start_date and end_date:
        sub_title = f"Thời gian xuất: Từ ngày {start_date} đến {end_date}"
    elif filter_type == 'month' and dash_month:
        sub_title = f"Thời gian xuất: Tháng {dash_month}" + (f"/{dash_year}" if dash_year else "")
    elif filter_type == 'quarter' and dash_quarter:
        sub_title = f"Thời gian xuất: Quý {dash_quarter}" + (f"/{dash_year}" if dash_year else "")
    elif dash_year:
        sub_title = f"Thời gian xuất: Năm {dash_year}"

    ws.merge_cells('A6:G6')
    ws['A6'] = sub_title
    ws['A6'].font = font_sub
    ws['A6'].alignment = Alignment(horizontal='center', vertical='center')

    # THÔNG TIN THỜI GIAN & NGƯỜI LẬP
    current_user = request.user.get_full_name() or request.user.username
    ws['A8'] = f"Ngày xuất báo cáo: {now.strftime('%d/%m/%Y %H:%M')}"
    ws['F8'] = f"Người lập: {current_user}"
    ws['F8'].font = font_bold

    # 4. TIÊU ĐỀ CỘT
    headers = ["STT", "Mã Đơn", "Khách Hàng", "Số Điện Thoại", "Ngày Đặt", "Hình Thức Thanh Toán", "Doanh Thu (VNĐ)"]
    ws.row_dimensions[10].height = 26

    for col_num, header_title in enumerate(headers, 1):
        cell = ws.cell(row=10, column=col_num)
        cell.value = header_title
        cell.font = font_header
        cell.fill = fill_header
        cell.alignment = Alignment(horizontal='center', vertical='center')

    # 5. DUYỆT DỮ LIỆU ĐƠN HÀNG THỰC TẾ
    row_idx = 11
    for i, ord in enumerate(orders, 1):
        ws.cell(row=row_idx, column=1, value=i).alignment = Alignment(horizontal='center')
        ws.cell(row=row_idx, column=2, value=f"#{ord.id}").alignment = Alignment(horizontal='center')
        ws.cell(row=row_idx, column=3, value=ord.full_name or "Khách vãng lai")
        ws.cell(row=row_idx, column=4, value=ord.phone or "")
        ws.cell(row=row_idx, column=5, value=ord.created_at.strftime('%d/%m/%Y %H:%M'))
        ws.cell(row=row_idx, column=6, value=ord.get_payment_method_display()).alignment = Alignment(horizontal='center')

        # Kiểm tra callable để tránh lỗi Decimal object is not callable
        if hasattr(ord, 'get_total_cost'):
            cost = ord.get_total_cost
            order_total = float(cost() if callable(cost) else cost)
        elif hasattr(ord, 'get_total_price'):
            price = ord.get_total_price
            order_total = float(price() if callable(price) else price)
        else:
            order_total = float(ord.total_price or 0)

        amount_cell = ws.cell(row=row_idx, column=7, value=order_total)
        amount_cell.number_format = '#,##0 "VNĐ"'
        amount_cell.alignment = Alignment(horizontal='right')

        # Thêm kẻ khung từng ô
        for col in range(1, 8):
            ws.cell(row=row_idx, column=col).border = thin_border

        row_idx += 1

    # 6. DÒNG TỔNG CỘNG HÀM SUM
    ws.row_dimensions[row_idx].height = 24
    ws.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=6)

    total_label = ws.cell(row=row_idx, column=1, value="TỔNG DOANH THU:")
    total_label.font = font_bold
    total_label.alignment = Alignment(horizontal='right', vertical='center')

    if row_idx > 11:
        total_sum_cell = ws.cell(row=row_idx, column=7, value=f"=SUM(G11:G{row_idx - 1})")
    else:
        total_sum_cell = ws.cell(row=row_idx, column=7, value=0)

    total_sum_cell.font = font_bold
    total_sum_cell.number_format = '#,##0 "VNĐ"'
    total_sum_cell.alignment = Alignment(horizontal='right', vertical='center')

    for col in range(1, 8):
        cell = ws.cell(row=row_idx, column=col)
        cell.fill = fill_total
        cell.border = thin_border

    # 7. KHU VỰC KÝ TÊN BÁO CÁO SẾP
    sign_row = row_idx + 3
    ws.cell(row=sign_row, column=2, value="NGƯỜI LẬP BÁO CÁO").font = font_bold
    ws.cell(row=sign_row, column=2).alignment = Alignment(horizontal='center')

    ws.cell(row=sign_row, column=6, value="GIÁM ĐỐC / QUẢN LÝ").font = font_bold
    ws.cell(row=sign_row, column=6).alignment = Alignment(horizontal='center')

    ws.cell(row=sign_row + 1, column=2, value="(Ký, ghi rõ họ tên)").font = font_sub
    ws.cell(row=sign_row + 1, column=2).alignment = Alignment(horizontal='center')

    ws.cell(row=sign_row + 1, column=6, value="(Ký và đóng dấu)").font = font_sub
    ws.cell(row=sign_row + 1, column=6).alignment = Alignment(horizontal='center')

    # 8. CĂN CHỈNH ĐỘ RỘNG CỘT TỰ ĐỘNG
    column_widths = {
        'A': 8,   # STT
        'B': 12,  # Mã Đơn
        'C': 25,  # Khách Hàng
        'D': 15,  # Số Điện Thoại
        'E': 18,  # Ngày Đặt
        'F': 25,  # Hình Thức TT
        'G': 20,  # Doanh Thu
    }
    for col_letter, width in column_widths.items():
        ws.column_dimensions[col_letter].width = width

    # 9. TRẢ FILE BÁO CÁO
    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    filename = f"Bao_Cao_Doanh_Thu_SamStore_{now.strftime('%m_%Y')}.xlsx"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    wb.save(response)

    return response

def create_payment_view(request, order_id):
  # 1. Lấy thông tin đơn hàng
  order = get_object_or_404(Order, id=order_id)
  method = (
      request.POST.get('payment_method', getattr(order, 'payment_method', ''))
      .strip()
      .lower()
  )

  # ==========================================
  # 1. VNPAY
  # ==========================================
  if method == 'vnpay':
    try:
      x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
      ipaddr = (
          x_forwarded_for.split(',')[0]
          if x_forwarded_for
          else request.META.get('REMOTE_ADDR', '127.0.0.1')
      )
      return_url = request.build_absolute_uri('/payment-return/')

      vnp = VNPay()
      vnp.requestData['vnp_Version'] = '2.1.0'
      vnp.requestData['vnp_Command'] = 'pay'
      vnp.requestData['vnp_TmnCode'] = settings.VNPAY_TMN_CODE
      vnp.requestData['vnp_Amount'] = int(order.total_price) * 100
      vnp.requestData['vnp_CurrCode'] = 'VND'
      vnp.requestData['vnp_TxnRef'] = str(order.id)
      vnp.requestData['vnp_OrderInfo'] = f'Thanh toan don hang {order.id}'
      vnp.requestData['vnp_OrderType'] = 'other'
      vnp.requestData['vnp_Locale'] = 'vn'
      vnp.requestData['vnp_CreateDate'] = datetime.now().strftime(
          '%Y%m%d%H%M%S'
      )
      vnp.requestData['vnp_IpAddr'] = ipaddr
      vnp.requestData['vnp_ReturnUrl'] = return_url

      payment_url = vnp.get_payment_url(
          settings.VNPAY_PAYMENT_URL, settings.VNPAY_HASH_SECRET
      )
      return redirect(payment_url)
    except Exception as e:
      print('=== LỖI CHI TIẾT VNPAY ===:', e)
      return JsonResponse(
          {
              'error': 'Không thể kết nối cổng thanh toán VNPAY. Vui lòng thử lại!',
              'details': str(e),
          },
          status=500,
      )

  # ==========================================
  # 2. MOMO
  elif method == 'momo':
      try:
          momo = MoMoPay(
              settings.MOMO_PARTNER_CODE,
              settings.MOMO_ACCESS_KEY,
              settings.MOMO_SECRET_KEY,
              settings.MOMO_ENDPOINT,
          )
          return_url = request.build_absolute_uri('/payment-return/')
          ipn_url = request.build_absolute_uri('/momo-ipn/')

          # Bỏ dấu # ở order_info
          res = momo.create_payment(
              order.id,
              int(order.total_price),
              f'Thanh toan don hang {order.id}',
              return_url,
              ipn_url,
          )
          print('MoMo Response Debug:', res)

          if isinstance(res, dict) and res.get('resultCode') == 0:
              return redirect(res.get('payUrl'))
          return JsonResponse(
              {'error': 'Lỗi khởi tạo MoMo', 'details': res}, status=400
          )
      except Exception as e:
          return JsonResponse(
              {'error': 'Lỗi kết nối MoMo', 'details': str(e)}, status=500
          )

  # ==========================================
  # 3. ZALOPAY
  # ==========================================
  elif method in ['zalopay', 'zalo_pay']:
    try:
      zalopay = ZaloPay(
          settings.ZALOPAY_APP_ID,
          settings.ZALOPAY_KEY1,
          settings.ZALOPAY_KEY2,
          settings.ZALOPAY_ENDPOINT,
      )
      return_url = request.build_absolute_uri('/payment-return/')
      callback_url = request.build_absolute_uri('/zalopay-callback/')

      res = zalopay.create_payment(
          order.id, int(order.total_price), return_url, callback_url
      )
      print('=== DEBUG ZALOPAY RESPONSE ===:', res)

      if isinstance(res, dict) and res.get('return_code') == 1:
        return redirect(res.get('order_url'))
      return JsonResponse(
          {'error': 'Lỗi khởi tạo ZaloPay', 'details': res}, status=400
      )
    except Exception as e:
      print('=== LỖI CHI TIẾT ZALOPAY ===:', e)
      return JsonResponse(
          {'error': 'Lỗi kết nối ZaloPay', 'details': str(e)}, status=500
      )

  # ==========================================
  # PHƯƠNG THỨC KHÔNG HỢP LỆ
  # ==========================================
  return JsonResponse(
      {'error': 'Phương thức thanh toán không hợp lệ'}, status=400
  )


# Webhooks nhận phản hồi tự động từ các cổng thanh toán
@csrf_exempt
def vnpay_ipn(request):
    input_data = request.GET.dict()
    vnp = VNPay()
    if vnp.validate_response(input_data, settings.VNPAY_HASH_SECRET):
        if input_data.get('vnp_ResponseCode') == '00':
            order_id = input_data.get('vnp_TxnRef')
            try:
                order = Order.objects.get(id=order_id)
                if not order.paid:
                    order.paid = True
                    order.status = 'Processing'
                    order.save()
                    send_order_confirmation_email(request, order)
                return JsonResponse({"RspCode": "00", "Message": "Confirm Success"})
            except Order.DoesNotExist:
                return JsonResponse({"RspCode": "01", "Message": "Order not found"})
    return JsonResponse({"RspCode": "97", "Message": "Invalid Checksum"})

@csrf_exempt
def momo_ipn(request):
    if request.method != 'POST':
        return JsonResponse({"status": "invalid_method"}, status=405)
    try:
        data = json.loads(request.body.decode('utf-8'))
        if str(data.get('resultCode')) != '0':
            return JsonResponse({"status": "failed"}, status=400)

        skip_verify = getattr(settings, 'MOMO_SKIP_VERIFY', False) and settings.DEBUG
        if not skip_verify:
            momo = MoMoPay(
                settings.MOMO_PARTNER_CODE,
                settings.MOMO_ACCESS_KEY,
                settings.MOMO_SECRET_KEY,
                settings.MOMO_ENDPOINT,
            )
            if not momo.verify_ipn_signature(data):
                return JsonResponse({"status": "invalid_signature"}, status=400)

        raw_order_id = str(data.get('orderId', ''))
        order_id = raw_order_id.split('_')[0] if '_' in raw_order_id else raw_order_id

        with transaction.atomic():
            order = Order.objects.select_for_update().filter(pk=order_id).first()
            if not order:
                return JsonResponse({"status": "order_not_found"}, status=404)
            already_paid = order.paid
            if not already_paid:
                order.paid = True
                order.status = 'Processing'
                order.save(update_fields=['paid', 'status'])

        if not already_paid:
            send_order_confirmation_email(request, order)
        return JsonResponse({"status": "success"})
    except Exception as e:
        return JsonResponse({"status": "error", "message": str(e)}, status=400)

def momo_qr_gate(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    try:
        raw_price = float(order.total_price)
        amount = int(raw_price * 1000) if 0 < raw_price < 1000 else int(raw_price)
    except (ValueError, TypeError):
        amount = 0

    memo_code = f"MOMO{order.id}"
    sepay_des = f"SEVQR{order.id}"
    bank_id = "vietinbank"
    account_no = "101870735303"
    account_name = "NGUYEN VU HOANG"
    sepay_qr_url = (
        f"https://qr.sepay.vn/img?bank={bank_id}&acc={account_no}"
        f"&template=compact&amount={amount}&des={sepay_des}&accountName={account_name}"
    )
    ipn_url = request.build_absolute_uri('/momo-ipn/')
    remaining_seconds = _get_retry_remaining_seconds(order)

    return render(request, 'samstore/momo_qr_gate.html', {
        'order': order,
        'amount': amount,
        'memo_code': memo_code,
        'sepay_des': sepay_des,
        'sepay_qr_url': sepay_qr_url,
        'ipn_url': ipn_url,
        'remaining_seconds': remaining_seconds,
    })

@csrf_exempt
def zalopay_callback(request):
    result = {}
    try:
        data_json = json.loads(request.body)
        data_str = data_json.get('data')
        req_mac = data_json.get('mac')
        zalopay = ZaloPay(settings.ZALOPAY_APP_ID, settings.ZALOPAY_KEY1, settings.ZALOPAY_KEY2, settings.ZALOPAY_ENDPOINT)

        if zalopay.verify_callback(data_str, req_mac):
            data_dict = json.loads(data_str)
            order_id = data_dict.get('app_trans_id').split('_')[1]
            order = Order.objects.get(id=order_id)
            order.paid = True  # Đã sửa is_paid -> paid
            order.status = 'Processing'
            order.save()
            send_order_confirmation_email(request, order)
            result = {"return_code": 1, "return_message": "success"}
        else:
            result = {"return_code": -1, "return_message": "mac not equal"}
    except Exception as e:
        result = {"return_code": 0, "return_message": str(e)}
    return JsonResponse(result)


def payment_return(request):
    # Hỗ trợ lấy order_id từ tất cả các cổng: VNPAY (vnp_TxnRef), MoMo (orderId), ZaloPay (apptransid / app_trans_id)
    order_id = request.GET.get('vnp_TxnRef') or request.GET.get('orderId') or request.GET.get(
        'apptransid') or request.GET.get('app_trans_id')

    # Nhận diện mã kết quả từ các cổng thanh toán
    result_code = request.GET.get('resultCode')  # MoMo (0 là thành công)
    vnp_response_code = request.GET.get('vnp_ResponseCode')  # VNPAY ('00' là thành công)
    zalo_return_code = request.GET.get('returncode')  # ZaloPay (1 là thành công, khác 1 là thất bại)

    is_failed = False
    message = 'Cảm ơn bạn! Đơn hàng đã được thanh toán và đang xử lý.'

    if result_code and str(result_code) != '0':
        is_failed = True
        message = 'Giao dịch thanh toán đã bị hủy hoặc từ chối bởi người dùng qua MoMo.'
    elif vnp_response_code and str(vnp_response_code) != '00':
        is_failed = True
        message = 'Giao dịch thanh toán qua VNPAY không thành công.'
    elif zalo_return_code and str(zalo_return_code) != '1':
        is_failed = True
        message = 'Giao dịch thanh toán qua ZaloPay không thành công hoặc đã bị hủy.'

    if order_id:
        # Xử lý cắt chuỗi nếu order_id dạng gộp (vd: 2024_107 hoặc app_trans_id chứa id đơn)
        if '_' in str(order_id):
            try:
                # Lấy phần tử cuối cùng sau dấu gạch dưới làm ID đơn hàng
                order_id = str(order_id).split('_')[-1]
            except IndexError:
                pass

        # Đảm bảo order_id là số nguyên an toàn trước khi query Database
        if str(order_id).isdigit():
            order = get_object_or_404(Order, id=int(order_id))
        else:
            order = get_object_or_404(Order, id=order_id)

        # Nếu thanh toán thất bại / hủy bỏ -> Hiện trang Thất bại/Thanh toán lại
        if is_failed:
            return render(request, 'samstore/payment_failed.html', {
                'order': order,
                'message': message
            })

        # Nếu thanh toán thành công -> Đổi trạng thái đơn, xóa giỏ hàng và hiện trang Thành công
        order.paid = True
        order.status = 'Processing'
        order.save()

        # Xóa giỏ hàng thành công ở đây
        cart = Cart(request)
        cart.clear()

        return render(request, 'samstore/order_created.html', {
            'order': order,
            'message': message
        })

    return redirect('home')

@csrf_exempt
def submit_support_ticket(request):
  if request.method == 'POST':
    full_name = request.POST.get('full_name')
    phone_number = request.POST.get('phone_number')
    email = request.POST.get('email', '')
    message = request.POST.get('message')

    if full_name and phone_number and message:
      SupportTicket.objects.create(
          full_name=full_name,
          phone_number=phone_number,
          email=email,
          message=message,
      )
      return JsonResponse(
          {'status': 'success', 'message': 'Đã gửi thông tin thành công!'}
      )

  return JsonResponse({'status': 'error', 'message': 'Dữ liệu không hợp lệ.'})


def create_chat_room(request):
  """Tạo phòng chat mới cho khách hàng vãng lai"""
  if request.method == 'POST':
    customer_name = request.POST.get('customer_name', 'Khách hàng')
    room = ChatRoom.objects.create(customer_name=customer_name)
    return JsonResponse(
        {'status': 'success', 'room_id': room.room_id, 'name': customer_name}
    )
  return JsonResponse({'status': 'error'})

@staff_member_required
@otp_required
def admin_chat_dashboard(request):
    chat_rooms = list(ChatRoom.objects.filter(is_active=True).order_by('-created_at'))
    for room in chat_rooms:
        room.is_online = bool(cache.get(f"chat_guest_online_{room.room_id}", 0))
    return render(request, 'samstore/admin_chat_dashboard.html', {'chat_rooms': chat_rooms})


@staff_member_required
def chat_rooms_status_api(request):
    rooms = ChatRoom.objects.filter(is_active=True).values_list('room_id', flat=True)
    online_ids = [rid for rid in rooms if cache.get(f"chat_guest_online_{rid}", 0)]
    return JsonResponse({'online_room_ids': online_ids})

def get_chat_history(request, room_id):
    room = get_object_or_404(ChatRoom, room_id=room_id)
    messages = room.messages.all().order_by('timestamp')
    data = []
    for msg in messages:
        data.append({
            'sender': msg.sender_name,
            'message': msg.message,
            'is_staff': msg.is_staff,
            'timestamp': msg.timestamp.strftime('%H:%M %d/%m')
        })
    return JsonResponse({'status': 'success', 'messages': data})

@login_required(login_url='login')
def profile_view(request):
    user = request.user
    profile, _ = UserProfile.objects.get_or_create(user=user)

    # 🔥 BỔ SUNG: Lấy địa chỉ mặc định từ Sổ địa chỉ (Address) để đồng bộ
    from .models import Address
    default_address = Address.objects.filter(user=user, is_default=True).first() or Address.objects.filter(user=user).first()

    if request.method == 'POST':
        user.first_name = request.POST.get('first_name', '')
        user.last_name = request.POST.get('last_name', '')
        user.email = request.POST.get('email', '')
        user.save()

        phone_num = request.POST.get('phone_number', '')
        addr_text = request.POST.get('address', '')

        profile.phone_number = phone_num
        profile.address = addr_text
        profile.save()

        # 🔥 BỔ SUNG: Đồng bộ thông tin qua Sổ địa chỉ (Address) mặc định
        if default_address:
            if phone_num:
                default_address.phone = phone_num
            if addr_text:
                default_address.street_address = addr_text
            default_address.save()
        elif addr_text:
            Address.objects.create(
                user=user,
                full_name=f"{user.last_name} {user.first_name}".strip() or user.username,
                phone=phone_num,
                street_address=addr_text,
                is_default=True
            )

        messages.success(request, "Cập nhật thông tin cá nhân thành công!")
        return redirect('profile')

    # 🔥 BỔ SUNG: Tự động hiển thị địa chỉ mặc định từ Sổ địa chỉ lên form nếu profile trống
    if default_address and not profile.address:
        profile.address = f"{default_address.street_address}{', ' + default_address.district if default_address.district else ''}, {default_address.city}".strip(', ')
    if default_address and not profile.phone_number:
        profile.phone_number = default_address.phone

    personal_coupons = []
    coupon_filter = Q(user=user, sent_via_web=True)
    if user.email:
        coupon_filter |= Q(subscriber__email__iexact=user.email, sent_via_web=True)
    personal_coupons = list(
        NewsletterCouponDispatch.objects.select_related('coupon', 'subscriber')
        .filter(coupon_filter)
        .order_by('-sent_at')[:10]
    )

    context = {
        'user': user,
        'profile': profile,
        'personal_coupons': personal_coupons,
    }
    return render(request, 'samstore/profile.html', context)


def apply_coupon(request):
    if request.method == 'POST':
        code = request.POST.get('coupon_code', '').strip()
        cart = Cart(request)

        raw_total = cart.get_total_price()
        try:
            cart_total = Decimal(str(raw_total))
        except Exception:
            cart_total = Decimal('0')

        if code:
            try:
                coupon = Coupon.objects.get(code__iexact=code)

                # 🔥 KIỂM TRA TỪNG ĐIỀU KIỆN ĐỂ BÁO LỖI CHÍNH XÁC CHO KHÁCH
                now = timezone.now()
                if not coupon.active or not (coupon.valid_from <= now <= coupon.valid_to):
                    messages.error(request, "Mã giảm giá đã hết hạn hoặc chưa đến thời gian sử dụng.")
                elif cart_total < coupon.min_order_amount:
                    messages.error(request,
                                   f"Đơn hàng chưa đạt giá trị tối thiểu để dùng mã này (Tối thiểu: {coupon.min_order_amount:,.0f}đ).".replace(
                                       ',', '.'))
                elif coupon.used_count >= coupon.max_uses:
                    messages.error(request, "Mã giảm giá này đã hết lượt sử dụng.")
                elif coupon.is_for_new_user_only and request.user.is_authenticated and Order.objects.filter(
                        user=request.user).exists():
                    messages.error(request, "Mã giảm giá này chỉ áp dụng cho khách hàng mới.")
                elif request.user.is_authenticated and coupon.excluded_users.filter(id=request.user.id).exists():
                    messages.error(request, "Tài khoản của bạn không được phép sử dụng mã giảm giá này.")
                elif request.user.is_authenticated and coupon.allowed_users.exists() and not coupon.allowed_users.filter(
                        id=request.user.id).exists():
                    messages.error(request, "Mã giảm giá này không dành cho tài khoản của bạn.")
                else:
                    # Nếu vượt qua tất cả điều kiện -> Áp dụng thành công
                    request.session['coupon_code'] = coupon.code
                    messages.success(request, f"Áp dụng mã giảm giá '{coupon.code}' thành công!")

            except Coupon.DoesNotExist:
                messages.error(request, "Mã giảm giá không tồn tại.")
        else:
            messages.error(request, "Vui lòng nhập mã giảm giá.")

    return redirect('cart_detail')


def remove_coupon(request):
    if 'coupon_code' in request.session:
        del request.session['coupon_code']
        messages.info(request, "Đã gỡ bỏ mã giảm giá.")
    return redirect('cart_detail')


def add_to_compare(request, product_id):
    product = get_object_or_404(Product, id=product_id)

    if 'comparison' not in request.session:
        request.session['comparison'] = []

    comparison_list = request.session['comparison']

    # Kiểm tra nếu danh sách đã có sản phẩm
    if comparison_list:
        # Lấy sản phẩm đầu tiên trong danh sách đang so sánh để kiểm tra danh mục (Category)
        first_product_id = comparison_list[0]
        first_product = Product.objects.filter(id=first_product_id).first()

        if first_product and first_product.category != product.category:
            # Nếu khác danh mục (Ví dụ: Đang so sánh Đồng hồ mà bấm so sánh Điện thoại)
            messages.warning(
                request,
                f"Bạn chỉ có thể so sánh các sản phẩm cùng loại ({first_product.category.name}). Danh sách so sánh đã được tự động làm mới cho sản phẩm này!"
            )
            # Reset danh sách, chỉ chứa riêng sản phẩm mới chọn
            comparison_list = [product_id]
        else:
            # Cùng danh mục thì tiến hành thêm vào bình thường nếu chưa có
            if product_id not in comparison_list:
                if len(comparison_list) < 3:  # Giới hạn tối đa 3 sản phẩm
                    comparison_list.append(product_id)
                else:
                    messages.error(request, "Bạn chỉ có thể so sánh tối đa 3 sản phẩm cùng lúc!")
    else:
        comparison_list.append(product_id)

    request.session['comparison'] = comparison_list
    request.session.modified = True

    return redirect(request.META.get('HTTP_REFERER', 'home'))


def remove_from_compare(request, product_id):
    if 'comparison' in request.session:
        comparison_list = request.session['comparison']
        if product_id in comparison_list:
            comparison_list.remove(product_id)
            request.session['comparison'] = comparison_list
            request.session.modified = True

    return redirect('comparison_view')


def comparison_view(request):
    comparison_ids = request.session.get('comparison', [])
    products = Product.objects.filter(id__in=comparison_ids)

    # 🔥 BỔ SUNG: Tự động trích xuất toàn bộ các tên thông số kỹ thuật (specifications) của các sản phẩm đang so sánh
    spec_keys = set()
    for product in products:
        if hasattr(product, 'specifications'):
            for spec in product.specifications.all():
                spec_keys.add(spec.name)

    # 🔥 BỔ SUNG: Tạo ma trận thông số linh động theo danh mục/sản phẩm
    spec_matrix = []
    for key in sorted(spec_keys):
        row = {'spec_name': key, 'values': []}
        for product in products:
            val = "--"
            if hasattr(product, 'specifications'):
                match = product.specifications.filter(name__iexact=key).first()
                if match:
                    val = match.value
            row['values'].append(val)
        spec_matrix.append(row)

    context = {
        'products': products,
        'spec_matrix': spec_matrix,  # <--- 🔥 THÊM BIẾN NÀY ĐỂ HIỂN THỊ MA TRẬN ĐỘNG RA HTML
    }
    return render(request, 'samstore/comparison.html', context)

def mark_all_notifications_read(request):
    if request.user.is_authenticated and request.user.is_staff:
        # Cập nhật tất cả thông báo chưa đọc thành đã đọc trong Database
        Notification.objects.filter(is_read=False).update(is_read=True)
        return JsonResponse({'status': 'success'})
    return JsonResponse({'status': 'unauthorized'}, status=403)

@login_required(login_url='login')
def retry_payment(request, order_id):
    """Xử lý cho phép thanh toán lại đơn hàng"""
    order = get_object_or_404(Order, id=order_id, user=request.user)

    if str(order.payment_method or '').strip().upper() == 'COD':
        messages.info(request, "Đơn hàng COD sẽ thanh toán khi nhận hàng, không áp dụng thanh toán lại.")
        return redirect('order_history')

    if not order.is_retry_eligible():
        messages.error(request, "Đơn hàng này đã hết hạn thanh toán (quá 15 phút) hoặc đã được xử lý!")
        return redirect('order_history')

    if request.method == 'POST':
        new_payment_method = request.POST.get('payment_method')
        if new_payment_method:
            order.payment_method = new_payment_method
            order.save(update_fields=['payment_method'])

    method_upper = str(order.payment_method or '').strip().upper()

    if method_upper in ['BANK_TRANSFER', 'BANK', 'MOMO']:
        return redirect('payment_gate', order_id=order.id)

    if method_upper in ['ZALOPAY', 'VNPAY']:
        payment_url = create_online_payment(request, order)
        if payment_url:
            return redirect(payment_url)
        messages.error(request, f"Không thể kết nối lại cổng {order.payment_method}. Vui lòng thử lại!")
        return redirect('order_history')

    return redirect('payment_gate', order_id=order.id)


@login_required(login_url='login')
def address_book(request):
    addresses = Address.objects.filter(user=request.user).order_by('-is_default', '-id')

    if request.method == 'POST':
        full_name = request.POST.get('full_name')
        phone = request.POST.get('phone')
        street_address = request.POST.get('street_address')
        district = request.POST.get('district', '')
        city = request.POST.get('city', 'TP. Hồ Chí Minh')
        address_type = request.POST.get('address_type', 'HOME')
        is_default = request.POST.get('is_default') == 'on'

        # Nếu là địa chỉ đầu tiên của user, tự động đặt làm mặc định
        if not addresses.exists():
            is_default = True

        Address.objects.create(
            user=request.user,
            full_name=full_name,
            phone=phone,
            street_address=street_address,
            district=district,
            city=city,
            address_type=address_type,
            is_default=is_default
        )
        messages.success(request, "Thêm địa chỉ mới thành công!")
        return redirect('address_book')

    return render(request, 'samstore/address_book.html', {'addresses': addresses})


@login_required(login_url='login')
def edit_address(request, address_id):
    """Chỉnh sửa thông tin địa chỉ trong sổ địa chỉ"""
    address = get_object_or_404(Address, id=address_id, user=request.user)

    if request.method == 'POST':
        address.full_name = request.POST.get('full_name', address.full_name)
        address.phone = request.POST.get('phone', address.phone)
        address.street_address = request.POST.get('street_address', address.street_address)
        address.district = request.POST.get('district', address.district)
        address.city = request.POST.get('city', address.city)
        address.address_type = request.POST.get('address_type', address.address_type)

        is_default = request.POST.get('is_default') == 'on'
        if is_default:
            address.is_default = True  # Model Address đã tự động xử lý bỏ các mặc định cũ khi save()

        address.save()
        messages.success(request, "Cập nhật địa chỉ thành công!")
        return redirect('address_book')

    return render(request, 'samstore/edit_address.html', {'address': address})


@login_required(login_url='login')
def set_default_address(request, address_id):
    """Đổi địa chỉ mặc định nhanh"""
    address = get_object_or_404(Address, id=address_id, user=request.user)
    address.is_default = True
    address.save()
    messages.success(request, "Đã đổi địa chỉ mặc định thành công!")
    return redirect('address_book')


@login_required(login_url='login')
def delete_address(request, address_id):
    """Xóa địa chỉ"""
    address = get_object_or_404(Address, id=address_id, user=request.user)
    address.delete()
    messages.success(request, "Đã xóa địa chỉ thành công!")
    return redirect('address_book')

@login_required(login_url='login')
@require_POST
def quick_add_address_api(request):
    """API AJAX thêm địa chỉ giao hàng mới nhanh tại trang Checkout"""
    try:
        full_name = request.POST.get('receiver_name') or request.POST.get('full_name')
        phone = request.POST.get('phone_number') or request.POST.get('phone')
        street_address = request.POST.get('detail_address') or request.POST.get('street_address')
        city = request.POST.get('city', 'TP. Hồ Chí Minh')
        district = request.POST.get('district', '')
        is_default = request.POST.get('is_default') == 'on'

        if not full_name or not phone or not street_address:
            return JsonResponse({'status': 'error', 'message': 'Vui lòng điền đầy đủ thông tin bắt buộc!'})

        # Nếu chưa có địa chỉ nào, tự động set làm mặc định
        user_addresses = Address.objects.filter(user=request.user)
        if not user_addresses.exists():
            is_default = True

        new_addr = Address.objects.create(
            user=request.user,
            full_name=full_name,
            phone=phone,
            street_address=street_address,
            district=district,
            city=city,
            is_default=is_default
        )

        return JsonResponse({
            'status': 'success',
            'address_id': new_addr.id,
            'address_text': f"{new_addr.full_name} - {new_addr.phone} - {new_addr.street_address}{', ' + new_addr.district if new_addr.district else ''}, {new_addr.city}"
        })
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': str(e)})

def add_bundle_to_cart(request, bundle_id):
    """Xử lý thêm cả 2 sản phẩm trong Combo vào giỏ hàng"""
    bundle = get_object_or_404(ProductBundle, id=bundle_id, active=True)
    cart = Cart(request)

    cart.add(product=bundle.main_product, quantity=1)
    cart.add(product=bundle.bundled_product, quantity=1)

    if 'bundle_discount' in request.session:
        del request.session['bundle_discount']

    bundle_disc = Decimal(str(getattr(bundle, 'discount_amount', 0) or 0))
    messages.success(
        request,
        f"Đã thêm Combo '{bundle.main_product.name} + {bundle.bundled_product.name}' vào giỏ hàng! Tiết kiệm {bundle_disc:,.0f} VNĐ."
    )
    return redirect('cart_detail')

@login_required(login_url='login')
@require_POST
def add_product_review(request, product_id):
    product = get_object_or_404(Product, id=product_id)
    rating = request.POST.get('rating', 5)
    content = request.POST.get('content', '').strip()
    image = request.FILES.get('image')
    video = request.FILES.get('video')

    if not content:
        messages.error(request, "Vui lòng nhập nội dung đánh giá!")
        redirect_param = product.slug if product.slug else product.id
        return redirect('product_detail', slug=redirect_param)

    try:
        rating_int = int(rating)
        if not (1 <= rating_int <= 5):
            rating_int = 5
    except ValueError:
        rating_int = 5

    # Lưu đánh giá (Phương thức save của model Review sẽ tự động lọc từ thô tục)
    Review.objects.create(
        product=product,
        user=request.user,
        rating=rating_int,
        content=content,
        image=image,
        video=video,
        is_approved=True
    )

    messages.success(request, "Cảm ơn bạn đã đánh giá sản phẩm!")
    redirect_param = product.slug if product.slug else product.id
    return redirect('product_detail', slug=redirect_param)

@require_POST
def newsletter_subscribe(request):
    email = request.POST.get('email', '').strip().lower()
    next_url = request.META.get('HTTP_REFERER') or '/'

    if not email:
        messages.error(request, "Vui lòng nhập địa chỉ email trước khi đăng ký.")
        return redirect(next_url)

    try:
        validate_email(email)
    except ValidationError:
        messages.error(request, "Địa chỉ email không hợp lệ.")
        return redirect(next_url)

    linked_user = request.user if request.user.is_authenticated else None
    if linked_user is None:
        linked_user = User.objects.filter(email__iexact=email).first()

    subscriber, created = NewsletterSubscriber.objects.get_or_create(
        email=email,
        defaults={
            'user': linked_user,
            'is_active': True,
        }
    )

    if created:
        messages.success(request, "Đăng ký nhận tin thành công! SamStore sẽ gửi ưu đãi đến email của bạn.")
    else:
        if not subscriber.is_active:
            subscriber.is_active = True
            if linked_user and not subscriber.user:
                subscriber.user = linked_user
            subscriber.save(update_fields=['is_active', 'user'])
            messages.success(request, "Đã kích hoạt lại nhận tin khuyến mãi cho email này.")
        else:
            if linked_user and not subscriber.user:
                subscriber.user = linked_user
                subscriber.save(update_fields=['user'])
            messages.info(request, "Email này đã đăng ký nhận tin trên SamStore trước đó.")

    return redirect(next_url)

@staff_member_required
@otp_required
def admin_newsletter_coupons(request):
    subscribers = NewsletterSubscriber.objects.select_related('user').filter(is_active=True).order_by('-created_at')
    coupons = Coupon.objects.filter(active=True).order_by('-id')
    dispatches = NewsletterCouponDispatch.objects.select_related('subscriber', 'user', 'coupon')[:30]

    if request.method == 'POST':
        selected_ids = request.POST.getlist('subscriber_ids')
        coupon_id = request.POST.get('coupon_id', '').strip()
        manual_code = request.POST.get('coupon_code', '').strip().upper()
        custom_message = request.POST.get('custom_message', '').strip()
        send_email_flag = request.POST.get('send_email') == 'on'
        send_web_flag = request.POST.get('send_web') == 'on'

        if not selected_ids:
            messages.error(request, "Vui lòng chọn ít nhất một người đăng ký để gửi coupon.")
            return redirect('admin_newsletter_coupons')

        if not send_email_flag and not send_web_flag:
            messages.error(request, "Vui lòng chọn gửi qua Email hoặc Thông báo trên web.")
            return redirect('admin_newsletter_coupons')

        selected_coupon = None
        final_code = manual_code
        if coupon_id:
            selected_coupon = Coupon.objects.filter(id=coupon_id).first()
            if selected_coupon and not final_code:
                final_code = selected_coupon.code.upper()

        if not final_code:
            messages.error(request, "Vui lòng chọn mã coupon có sẵn hoặc nhập mã giảm giá.")
            return redirect('admin_newsletter_coupons')

        target_subs = subscribers.filter(id__in=selected_ids)
        sent_count = 0

        for sub in target_subs:
            target_user = sub.user or User.objects.filter(email__iexact=sub.email).first()
            if target_user and not sub.user:
                sub.user = target_user
                sub.save(update_fields=['user'])

            # Gán riêng user vào allowed_users nếu có chọn Coupon có sẵn trong DB
            if selected_coupon and target_user:
                selected_coupon.allowed_users.add(target_user)

            body_text = (
                f"Xin chào {sub.email},\n\n"
                f"SamStore gửi tặng bạn mã ưu đãi riêng: {final_code}\n"
                + (f"Ghi chú: {custom_message}\n" if custom_message else "")
                + "\nÁp dụng ngay tại giỏ hàng trên SamStore!"
            )

            email_ok = False
            web_ok = False

            if send_email_flag:
                try:
                    sender = getattr(settings, 'DEFAULT_FROM_EMAIL', 'SamStore <noreply@samstore.com>')
                    send_mail(
                        subject=f"[SamStore] Mã ưu đãi dành riêng cho bạn: {final_code}",
                        message=body_text,
                        from_email=sender,
                        recipient_list=[sub.email],
                        fail_silently=False,
                    )
                    email_ok = True
                except Exception as e:
                    print(f"❌ Lỗi gửi coupon email tới {sub.email}: {e}")

            if send_web_flag:
                NewsletterCouponDispatch.objects.create(
                    subscriber=sub,
                    user=target_user,
                    coupon=selected_coupon,
                    coupon_code=final_code,
                    custom_message=custom_message or f"Mã ưu đãi dành riêng cho bạn: {final_code}",
                    sent_via_email=email_ok,
                    sent_via_web=True,
                )
                if target_user:
                    Notification.objects.create(
                        title=f"Ưu đãi riêng: {final_code}",
                        message=custom_message or f"Tài khoản của bạn nhận được mã giảm giá {final_code} từ SamStore.",
                    )
                web_ok = True
            elif email_ok:
                NewsletterCouponDispatch.objects.create(
                    subscriber=sub,
                    user=target_user,
                    coupon=selected_coupon,
                    coupon_code=final_code,
                    custom_message=custom_message or f"Mã ưu đãi dành riêng cho bạn: {final_code}",
                    sent_via_email=True,
                    sent_via_web=False,
                )

            if email_ok or web_ok:
                sent_count += 1

        messages.success(request, f"Đã xử lý gửi mã {final_code} cho {sent_count} người nhận.")
        return redirect('admin_newsletter_coupons')

    context = {
        'subscribers': subscribers,
        'coupons': coupons,
        'dispatches': dispatches,
    }
    return render(request, 'samstore/admin_newsletter_coupons.html', context)

INFO_PAGES = {
    'gioi-thieu': {
        'group': 'Về SamStore',
        'title': 'Giới thiệu về SamStore',
        'subtitle': 'Đại lý uỷ quyền sản phẩm Samsung chính hãng tại Việt Nam',
        'updated_at': '06/2026',
        'sections': [
            {
                'heading': 'Cam kết đại lý uỷ quyền chính hãng',
                'paragraphs': [
                    'Từ tháng 06/2026, SamStore chính thức là đại lý uỷ quyền Samsung tại Việt Nam, mang đến cho khách hàng các sản phẩm Galaxy, thiết bị đeo, phụ kiện và dịch vụ chính hãng với mức giá cạnh tranh.',
                    'Toàn bộ sản phẩm được phân phối thông qua Samsung Việt Nam, đảm bảo nguyên seal, đầy đủ hóa đơn/chứng từ và chế độ bảo hành chính hãng 12 tháng tại các trung tâm bảo hành uỷ quyền trên toàn quốc.',
                ],
            },
            {
                'heading': 'Trải nghiệm mua sắm & hỗ trợ tận tâm',
                'paragraphs': [
                    'SamStore chú trọng trải nghiệm mua sắm minh bạch từ khâu tư vấn sản phẩm, so sánh cấu hình, áp dụng ưu đãi cá nhân hóa đến giao hàng và hậu mãi.',
                    'Đội ngũ tư vấn và hỗ trợ trực tuyến luôn sẵn sàng đồng hành cùng bạn trong suốt quá trình chọn mua và sử dụng thiết bị.',
                ],
            },
        ],
    },
    'phuong-thuc-thanh-toan': {
        'group': 'Về SamStore',
        'title': 'Phương thức thanh toán',
        'subtitle': 'Đa dạng hình thức thanh toán linh hoạt, an toàn tại SamStore',
        'updated_at': '2026',
        'sections': [
            {
                'heading': 'Các hình thức thanh toán được hỗ trợ',
                'paragraphs': [
                    'Thanh toán khi nhận hàng (COD): Bạn kiểm tra tình trạng gói hàng bên ngoài và thanh toán trực tiếp cho nhân viên giao hàng.',
                    'Chuyển khoản ngân hàng / QR (SePay): Chuyển khoản nhanh qua mã QR hiển thị trên trang thanh toán với nội dung đơn hàng tự động nhận diện.',
                    'Ví điện tử & cổng thanh toán trực tuyến (MoMo, VNPay): Thanh toán nhanh chóng qua ứng dụng hoặc thẻ liên kết trên thiết bị của bạn.',
                ],
            },
            {
                'heading': 'Lưu ý khi thanh toán trực tuyến',
                'paragraphs': [
                    'Vui lòng giữ nguyên mã nội dung chuyển khoản hoặc hoàn tất giao dịch trong thời gian hiệu lực để hệ thống cập nhật trạng thái đơn hàng nhanh nhất.',
                    'Nếu giao dịch bị gián đoạn nhưng tài khoản đã bị trừ tiền, hãy liên hệ hotline hoặc gửi mã đơn hàng để được kiểm tra và đối soát.',
                ],
            },
        ],
    },
    'chinh-sach-bao-mat': {
        'group': 'Hỗ trợ khách hàng',
        'title': 'Chính sách bảo mật',
        'subtitle': 'Cam kết bảo vệ thông tin cá nhân và dữ liệu giao dịch của khách hàng',
        'updated_at': '2026',
        'sections': [
            {
                'heading': 'Thu thập và mục đích sử dụng thông tin',
                'paragraphs': [
                    'SamStore thu thập các thông tin cần thiết như họ tên, số điện thoại, email, địa chỉ nhận hàng và lịch sử đơn hàng nhằm xử lý giao hàng, xuất hóa đơn/xác nhận đơn và chăm sóc khách hàng.',
                    'Nếu bạn đăng ký nhận bản tin, email của bạn chỉ được dùng để gửi thông tin sản phẩm mới, chương trình ưu đãi hoặc mã giảm giá từ SamStore.',
                ],
            },
            {
                'heading': 'Bảo vệ dữ liệu và quyền của khách hàng',
                'paragraphs': [
                    'Thông tin cá nhân của bạn không bị bán hoặc trao đổi trái phép cho bên thứ ba không liên quan; chỉ chia sẻ với đơn vị vận chuyển hoặc cổng thanh toán khi phục vụ trực tiếp cho đơn hàng.',
                    'Bạn có thể cập nhật thông tin hồ sơ, sổ địa chỉ hoặc yêu cầu hỗ trợ qua email uahoang22@gmail.com.',
                ],
            },
        ],
    },
    'chinh-sach-hoat-dong-chung': {
        'group': 'Hỗ trợ khách hàng',
        'title': 'Chính sách hoạt động chung',
        'subtitle': 'Quy định chung khi truy cập và đặt mua sản phẩm tại SamStore',
        'updated_at': '2026',
        'sections': [
            {
                'heading': 'Nguyên tắc giao dịch minh bạch',
                'paragraphs': [
                    'Giá bán, chương trình khuyến mãi, mã giảm giá (coupon) và tình trạng tồn kho được hiển thị rõ ràng trước khi khách hàng xác nhận đặt hàng.',
                    'SamStore có quyền từ chối hoặc liên hệ xác nhận lại với các đơn hàng có dấu hiệu đặt nhầm, sai thông tin liên hệ hoặc vượt quá số lượng tồn kho thực tế.',
                ],
            },
            {
                'heading': 'Trách nhiệm của khách hàng và SamStore',
                'paragraphs': [
                    'Khách hàng cần cung cấp thông tin nhận hàng chính xác và phối hợp nhận hàng khi đơn vị giao hàng liên hệ.',
                    'SamStore chịu trách nhiệm đảm bảo sản phẩm giao đúng mô tả, đóng gói cẩn thận và hỗ trợ xử lý khiếu nại theo chính sách hiện hành.',
                ],
            },
        ],
    },
    'chinh-sach-tra-gop': {
        'group': 'Hỗ trợ khách hàng',
        'title': 'Chính sách trả góp',
        'subtitle': 'Giải pháp chia nhỏ chi phí mua sắm thiết bị công nghệ',
        'updated_at': '2026',
        'sections': [
            {
                'heading': 'Điều kiện và hình thức tham gia',
                'paragraphs': [
                    'Áp dụng cho các sản phẩm đủ điều kiện theo chương trình của SamStore và đối tác tài chính/thanh toán tại từng thời điểm.',
                    'Khách hàng có thể lựa chọn kỳ hạn linh hoạt tùy theo giá trị đơn hàng và điều kiện xét duyệt của đơn vị cung cấp dịch vụ trả góp.',
                ],
            },
            {
                'heading': 'Tư vấn hồ sơ và chi phí',
                'paragraphs': [
                    'Trước khi chốt gói trả góp, bạn nên kiểm tra kỹ lãi suất (nếu có), phí chuyển đổi, phí hồ sơ và tổng số tiền phải trả hàng tháng.',
                    'Liên hệ hotline 24810070 (8h00 - 22h00) để được nhân viên hướng dẫn chi tiết theo từng sản phẩm.',
                ],
            },
        ],
    },
    'chinh-sach-giao-hang': {
        'group': 'Hỗ trợ khách hàng',
        'title': 'Chính sách giao hàng',
        'subtitle': 'Thông tin thời gian, phạm vi và quy trình giao nhận đơn hàng',
        'updated_at': '2026',
        'sections': [
            {
                'heading': 'Thời gian xử lý và giao hàng',
                'paragraphs': [
                    'Đơn hàng sau khi đặt thành công sẽ được kiểm kho, đóng gói và bàn giao cho đơn vị vận chuyển trong thời gian sớm nhất (trừ các ngày lễ, Tết hoặc cao điểm).',
                    'Thời gian dự kiến nhận hàng phụ thuộc vào khu vực giao nhận (nội thành TP. Hồ Chí Minh hoặc các tỉnh/thành khác) và điều kiện vận chuyển thực tế.',
                ],
            },
            {
                'heading': 'Kiểm tra hàng khi nhận',
                'paragraphs': [
                    'Khuyến khích bạn quay video quá trình mở hộp và kiểm tra ngoại quan sản phẩm ngay khi nhận hàng để thuận tiện đối chiếu nếu phát sinh lỗi vận chuyển.',
                    'Trường hợp giao trễ hoặc cần đổi địa chỉ/thời gian nhận, vui lòng liên hệ sớm với SamStore để được hỗ trợ.',
                ],
            },
        ],
    },
    'chinh-sach-bao-hanh-va-doi-tra': {
        'group': 'Hỗ trợ khách hàng',
        'title': 'Chính sách bảo hành và đổi trả',
        'subtitle': 'Quyền lợi bảo hành chính hãng và hỗ trợ đổi trả minh bạch',
        'updated_at': '2026',
        'sections': [
            {
                'heading': 'Bảo hành chính hãng',
                'paragraphs': [
                    'Sản phẩm Samsung chính hãng được bảo hành 12 tháng theo chính sách của Samsung Việt Nam tại các trung tâm bảo hành uỷ quyền.',
                    'Các lỗi thuộc phạm vi bảo hành sẽ được kiểm tra và xử lý theo quy định của hãng; các hư hỏng do rơi vỡ, vào nước, cháy nổ hoặc can thiệp trái phép có thể không nằm trong diện bảo hành miễn phí.',
                ],
            },
            {
                'heading': 'Hỗ trợ đổi trả',
                'paragraphs': [
                    'Nếu sản phẩm gặp lỗi kỹ thuật từ nhà sản xuất trong thời hạn đổi trả hoặc giao sai mẫu/thiếu phụ kiện so với đơn đặt, hãy liên hệ SamStore kèm mã đơn hàng để được hướng dẫn.',
                    'Sản phẩm đổi trả cần giữ đầy đủ hộp, phụ kiện đi kèm và tình trạng ban đầu theo quy định kiểm tra.',
                ],
            },
        ],
    },
    'huong-dan-thanh-toan': {
        'group': 'Hỗ trợ khách hàng',
        'title': 'Hướng dẫn thanh toán',
        'subtitle': 'Các bước đặt hàng và thanh toán nhanh chóng trên SamStore',
        'updated_at': '2026',
        'sections': [
            {
                'heading': 'Quy trình đặt hàng & áp dụng ưu đãi',
                'paragraphs': [
                    'Bước 1: Chọn sản phẩm, thêm vào giỏ hàng (hoặc áp dụng mã ưu đãi/coupon tại trang Giỏ hàng) và bấm tiến hành thanh toán.',
                    'Bước 2: Điền đầy đủ thông tin người nhận, địa chỉ giao hàng và chọn phương thức thanh toán phù hợp (COD, chuyển khoản QR hoặc ví/cổng thanh toán trực tuyến).',
                ],
            },
            {
                'heading': 'Xác nhận và theo dõi đơn hàng',
                'paragraphs': [
                    'Sau khi hoàn tất đặt hàng, bạn có thể theo dõi trạng thái đơn trong mục Lịch sử đơn hàng (với tài khoản đã đăng nhập) hoặc qua email xác nhận.',
                    'Nếu cần hỗ trợ thêm trong quá trình thanh toán, vui lòng gọi hotline 24810070 (8h00 - 22h00) hoặc gửi email tới uahoang22@gmail.com.',
                ],
            },
        ],
    },
}


def info_page(request, slug):
    page = INFO_PAGES.get(slug)
    if not page:
        raise Http404("Trang thông tin không tồn tại")

    related_links = [
        {'slug': k, 'title': v['title'], 'group': v['group']}
        for k, v in INFO_PAGES.items()
    ]

    return render(request, 'samstore/info_page.html', {
        'page': page,
        'current_slug': slug,
        'related_links': related_links,
    })

@staff_member_required
@require_POST
def reset_room_bot(request):
    """Nhường lại quyền trả lời cho SamBot (staff_assigned = False) theo room_id"""
    room_id = ""
    if request.content_type and "application/json" in request.content_type:
        try:
            body = json.loads(request.body.decode("utf-8"))
            room_id = str(body.get("room_id", "")).strip()
        except Exception:
            room_id = ""
    if not room_id:
        room_id = str(request.POST.get("room_id", "")).strip()

    if not room_id:
        return JsonResponse({"status": "error", "message": "Thiếu room_id"}, status=400)

    updated = ChatRoom.objects.filter(room_id=room_id).update(staff_assigned=False, is_active=True)
    if not updated:
        return JsonResponse({"status": "error", "message": "Không tìm thấy phòng chat"}, status=404)

    return JsonResponse({"status": "success", "room_id": room_id, "staff_assigned": False})

@staff_member_required
def search_chat_products_api(request):
    q = (request.GET.get('q') or '').strip()
    qs = Product.objects.all()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(slug__icontains=q))
    qs = qs.order_by('-id')[:12]

    items = []
    for p in qs:
        img_url = p.image.url if getattr(p, 'image', None) else '/static/images/default.jpg'
        slug_val = str(p.slug) if getattr(p, 'slug', None) else str(p.id)
        price_str = f"{p.price:,.0f} VNĐ" if getattr(p, 'price', None) is not None else "Liên hệ"
        items.append({
            'id': p.id,
            'name': p.name,
            'price': price_str,
            'image_url': img_url,
            'slug': slug_val,
        })
    return JsonResponse({'products': items})



def restore_order_stock(order_id):
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(pk=order_id).first()
        if not order or order.stock_restored:
            return False

        items = list(order.items.select_related('product'))
        for item in items:
            Product.objects.filter(pk=item.product_id).update(stock=F('stock') + item.quantity)

        order.stock_restored = True
        order.save(update_fields=['stock_restored'])
        return True

def _get_retry_remaining_seconds(order):
    if hasattr(order, 'remaining_retry_seconds'):
        val = order.remaining_retry_seconds
        return max(0, int(val() if callable(val) else val))
    if getattr(order, 'created_at', None):
        elapsed = (timezone.now() - order.created_at).total_seconds()
        return max(0, int(15 * 60 - elapsed))
    return 15 * 60

@login_required(login_url='login')
@require_POST
def cancel_payment(request, order_id):
    order = get_object_or_404(Order, id=order_id, user=request.user)

    if order.paid or str(order.status).lower() in ['delivered', 'completed']:
        messages.warning(request, "Đơn hàng đã thanh toán hoặc hoàn tất, không thể hủy.")
        return redirect('order_history')

    if str(order.status).lower() not in ['canceled', 'cancelled']:
        order.status = 'Canceled'
        order.paid = False
        order.save(update_fields=['status', 'paid'])
        restore_order_stock(order.id)
        messages.info(request, f"Đã hủy thanh toán đơn hàng #{order.id} và hoàn tồn kho.")

    return redirect('order_history')


@login_required(login_url='login')
def zalopay_qr_gate(request, order_id):
    order = get_object_or_404(Order, id=order_id, user=request.user)

    try:
        raw_price = float(order.total_price)
        amount = int(raw_price * 1000) if 0 < raw_price < 1000 else int(raw_price)
    except (ValueError, TypeError):
        amount = 0

    memo_code = f"ZLP{order.id}"
    sepay_des = f"SEVQR{order.id}"
    bank_id = "vietinbank"
    account_no = "101870735303"
    account_name = "NGUYEN VU HOANG"
    sepay_qr_url = (
        f"https://qr.sepay.vn/img?bank={bank_id}&acc={account_no}"
        f"&template=compact&amount={amount}&des={sepay_des}&accountName={account_name}"
    )
    remaining_seconds = _get_retry_remaining_seconds(order)

    return render(request, 'samstore/zalopay_qr_gate.html', {
        'order': order,
        'amount': amount,
        'memo_code': memo_code,
        'sepay_des': sepay_des,
        'sepay_qr_url': sepay_qr_url,
        'remaining_seconds': remaining_seconds,
    })