from django.db import models
from django.contrib import admin
from django.db.models import Sum, F  # Dùng để tính toán tổng doanh thu
from django.contrib.auth.models import User  # Dùng để đếm số lượng khách hàng
from django import forms
from django.utils.html import format_html
from django.core.exceptions import ValidationError
from django.contrib import messages
from .models import Category, Product, Order, OrderItem, Review, ProductSpecification, TradeInDevice, Coupon, TradeInRequest, ProductBundle, \
    News, Service
from collections import defaultdict
import json
from django.utils.dateparse import parse_date
from datetime import datetime, date
from django.utils import timezone
from django.urls import reverse, NoReverseMatch
from .models import ArticleCategory, Article
from ckeditor.widgets import CKEditorWidget
from django.contrib.admin import SimpleListFilter
from .models import Review
from .models import NewsletterSubscriber
from .views import restore_order_stock
# ==========================================================================
# 📊 CƠ CHẾ COORD INJECTION QUA EACH_CONTEXT (KHẮC PHỤC TRIỆT ĐỂ LỖI TRỐNG DỮ LIỆU)
# ==========================================================================
original_each_context = admin.site.each_context
class QuarterListFilter(SimpleListFilter):
    title = 'Chọn Quý'
    parameter_name = 'quarter'

    def lookups(self, request, model_admin):
        return (
            ('1', 'Quý 1'),
            ('2', 'Quý 2'),
            ('3', 'Quý 3'),
            ('4', 'Quý 4'),
        )

    def queryset(self, request, queryset):
        if self.value():
            # Logic lọc theo quý (Ví dụ năm 2026)
            year = int(request.GET.get('year', date.today().year))
            if self.value() == '1': return queryset.filter(created_at__month__range=(1, 3), created_at__year=year)
            if self.value() == '2': return queryset.filter(created_at__month__range=(4, 6), created_at__year=year)
            if self.value() == '3': return queryset.filter(created_at__month__range=(7, 9), created_at__year=year)
            if self.value() == '4': return queryset.filter(created_at__month__range=(10, 12), created_at__year=year)
        return queryset

class StatusGroupFilter(SimpleListFilter):
    title = 'Trạng thái đơn' # Tiêu đề hiển thị ở thanh bên phải
    parameter_name = 'status_group' # Tên tham số xuất hiện trên URL (?status_group=...)

    def lookups(self, request, model_admin):
        # Định nghĩa các nút bấm sẽ hiển thị ở thanh bên phải
        return (
            ('pending', 'Chờ xử lý'),
            ('confirmed', 'Đã xác nhận (Tất cả đơn đang xử lý/giao)')
        )

    def queryset(self, request, queryset):
        # Logic lọc dữ liệu tương ứng khi bấm vào từng nút
        if self.value() == 'pending':
            return queryset.filter(status='Pending')
        if self.value() == 'confirmed':
            # Gom toàn bộ 3 trạng thái Đã xác nhận vào đây
            return queryset.filter(status__in=['Processing', 'Shipped', 'Delivered'])
        return queryset


def custom_each_context(request):
    context = original_each_context(request)

    # Lấy đường dẫn trang chủ admin chuẩn quy hoạch của Django
    try:
        admin_index_url = reverse('admin:index')
    except NoReverseMatch:
        admin_index_url = '/admin/'

    # Chỉ tính toán số liệu Dashboard khi người dùng tải đúng trang chủ Admin
    if request.path == admin_index_url:
        filter_type = request.GET.get('filter_type', 'all')
        start_date_str = request.GET.get('start_date', '')
        end_date_str = request.GET.get('end_date', '')

        # Bổ sung nhận diện dropdown động từ giao diện dashboard gửi về
        dash_year = request.GET.get('dash_year', '')
        dash_quarter = request.GET.get('dash_quarter', '')
        dash_month = request.GET.get('dash_month', '')

        start_filter = None
        end_filter = None
        today = timezone.now().date()

        # 🔥 ƯU TIÊN 1: Nếu người dùng TỰ CHỌN ngày ở ô lịch và bấm "Áp dụng"
        if start_date_str or end_date_str:
            filter_type = 'custom'
            if start_date_str:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
                start_filter = datetime.combine(start_date, datetime.min.time())
            if end_date_str:
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
                end_filter = datetime.combine(end_date, datetime.max.time())

        # 📊 ƯU TIÊN 2: Nếu sử dụng dropdown động (Năm / Quý / Tháng)
        elif dash_year or dash_quarter or dash_month:
            chosen_year = today.year
            if dash_year:
                try:
                    chosen_year = int(str(dash_year).replace('.', '').replace(',', ''))
                except ValueError:
                    pass

            if dash_quarter:
                filter_type = 'quarter'
                q = int(dash_quarter)
                start_filter = datetime.combine(date(chosen_year, 3 * q - 2, 1), datetime.min.time())
                if q == 1:
                    end_date = date(chosen_year, 3, 31)
                elif q == 2:
                    end_date = date(chosen_year, 6, 30)
                elif q == 3:
                    end_date = date(chosen_year, 9, 30)
                else:
                    end_date = date(chosen_year, 12, 31)
                end_filter = datetime.combine(end_date, datetime.max.time())

            elif dash_month:
                filter_type = 'month'
                m = int(dash_month)
                start_filter = datetime.combine(date(chosen_year, m, 1), datetime.min.time())
                if m == 12:
                    end_date = date(chosen_year, 12, 31)
                else:
                    end_date = date(chosen_year, m + 1, 1) - timezone.timedelta(days=1)
                end_filter = datetime.combine(end_date, datetime.max.time())

            else:
                filter_type = 'year'
                start_filter = datetime.combine(date(chosen_year, 1, 1), datetime.min.time())
                end_date = date(chosen_year, 12, 31)
                end_filter = datetime.combine(end_date, datetime.max.time())

        # ⚡ ƯU TIÊN 3: Chạy tính toán tự động theo các nút bấm nhanh dựa trên năm hiện tại
        else:
            if filter_type == 'day':
                start_filter = datetime.combine(today, datetime.min.time())
                end_filter = datetime.combine(today, datetime.max.time())
            elif filter_type == 'month':
                start_of_month = today.replace(day=1)
                start_filter = datetime.combine(start_of_month, datetime.min.time())
                end_filter = datetime.combine(today, datetime.max.time())
            elif filter_type == 'quarter':
                quarter = (today.month - 1) // 3 + 1
                start_of_quarter = date(today.year, 3 * quarter - 2, 1)
                start_filter = datetime.combine(start_of_quarter, datetime.min.time())
                end_filter = datetime.combine(today, datetime.max.time())
            elif filter_type == 'year':
                start_of_year = date(today.year, 1, 1)
                start_filter = datetime.combine(start_of_year, datetime.min.time())
                end_filter = datetime.combine(today, datetime.max.time())

        # Đồng bộ timezone cho các bộ lọc thời gian
        if timezone.is_aware(timezone.now()):
            if start_filter: start_filter = timezone.make_aware(start_filter)
            if end_filter: end_filter = timezone.make_aware(end_filter)

        # Cập nhật ngược lại ô lịch trên UI để hiển thị đúng khoảng thời gian đang lọc
        context['start_date'] = start_date_str
        context['end_date'] = end_date_str
        context['filter_type'] = filter_type

        # (Giữ nguyên toàn bộ phần tính toán order_query, item_query và render Chart phía dưới của bạn...)
        # Khởi tạo query gốc
        order_query = Order.objects.all()
        item_query = OrderItem.objects.all()

        # 🔥 Thực hiện lọc dữ liệu nghiêm ngặt trong Database theo mốc thời gian đã tính toán
        if start_filter:
            order_query = order_query.filter(created_at__gte=start_filter)
            item_query = item_query.filter(order__created_at__gte=start_filter)
        if end_filter:
            order_query = order_query.filter(created_at__lte=end_filter)
            item_query = item_query.filter(order__created_at__lte=end_filter)

        # Tính tổng doanh thu SQL dựa trên các đơn hàng đã lọc và đã thanh toán (paid=True)
        revenue_data = item_query.filter(order__paid=True).aggregate(total=Sum(F('price') * F('quantity')))
        context['total_revenue'] = revenue_data['total'] or 0
        context['total_orders'] = order_query.count()

        # Thống kê trạng thái đơn hàng dựa trên tập dữ liệu đã lọc thời gian (Đã chuyển về đúng vị trí)
        context['confirmed_orders'] = order_query.filter(status__in=['Processing', 'Shipped', 'Delivered']).count()
        context['cancelled_orders'] = order_query.filter(status='Canceled').count()
        context['unpaid_orders'] = order_query.filter(paid=False).exclude(status='Canceled').count()
        context['paid_orders'] = order_query.filter(paid=True).count()

        # --- ĐOẠN TÍNH TỶ LỆ HỦY ĐƠN (Đặt đúng vị trí sau khi đã có total_orders và cancelled_orders) ---
        total_cnt = context['total_orders']
        if total_cnt > 0:
            context['cancelled_rate'] = round((context['cancelled_orders'] / total_cnt) * 100, 1)
        else:
            context['cancelled_rate'] = 0

        # --- XỬ LÝ ĐỒNG BỘ ĐỒ THỊ ---
        orders_values = order_query.values('paid', 'status', 'created_at')
        items_values = item_query.filter(order__paid=True).values('price', 'quantity', 'order__created_at')

        months_set = set()
        for o in orders_values:
            if o['created_at']:
                months_set.add(o['created_at'].strftime('Tháng %m/%Y'))
        for item in items_values:
            if item['order__created_at']:
                months_set.add(item['order__created_at'].strftime('Tháng %m/%Y'))

        sorted_months = sorted(list(months_set),
                               key=lambda x: [int(i) for i in x.replace('Tháng ', '').split('/')][::-1])
        if not sorted_months:
            sorted_months = ['Chưa có dữ liệu']

        revenue_map = defaultdict(float)
        for item in items_values:
            m_key = item['order__created_at'].strftime('Tháng %m/%Y')
            revenue_map[m_key] += float(item['price'] or 0) * int(item['quantity'] or 0)

        order_count_map = defaultdict(int)
        payment_timeline = {
            'unpaid': [0] * len(sorted_months),
            'paid': [0] * len(sorted_months),
            'cancelled': [0] * len(sorted_months),
        }

        for o in orders_values:
            if o['created_at']:
                m_key = o['created_at'].strftime('Tháng %m/%Y')
                order_count_map[m_key] += 1
                idx = sorted_months.index(m_key)

                if o['status'] == 'Canceled':
                    payment_timeline['cancelled'][idx] += 1
                elif o['paid'] == True:
                    payment_timeline['paid'][idx] += 1
                else:
                    payment_timeline['unpaid'][idx] += 1

        context['chart_labels'] = json.dumps(sorted_months)
        context['chart_revenue_values'] = json.dumps([revenue_map[m] for m in sorted_months])
        context['chart_order_values'] = json.dumps([order_count_map[m] for m in sorted_months])
        context['payment_timeline_json'] = json.dumps(payment_timeline)
        context['total_users'] = User.objects.filter(is_superuser=False, is_staff=False).count()
        try:
            top_viewed_products = Product.objects.all().order_by('-view_count')[:5]
            context['top_products'] = [
                {
                    'id': p.id,
                    'slug': getattr(p, 'slug', ''),  # 🔥 THÊM TRƯỜNG SLUG Ở ĐÂY
                    'name': p.name,
                    'views': getattr(p, 'view_count', 0),
                    'price': p.price
                } for p in top_viewed_products
            ]
        except Exception:
            context['top_products'] = []

    return context


# Tiến hành bẻ luồng dữ liệu của hệ thống Admin Django toàn cục
admin.site.each_context = custom_each_context


# ==========================================================================
# FORM CHẶN ĐỔI TRẠNG THÁI KHI ĐƠN HÀNG ĐÃ GIAO THÀNH CÔNG (DELIVERED)
# ==========================================================================
class OrderAdminForm(forms.ModelForm):
    class Meta:
        model = Order
        fields = '__all__'
        widgets = {
            'paid': forms.Select(choices=[(True, 'Đã thanh toán'), (False, 'Chưa thanh toán')])
        }

    def clean_status(self):
        status = self.cleaned_data.get('status')
        if self.instance and self.instance.pk:
            original_status = Order.objects.get(pk=self.instance.pk).status
            if original_status == 'Delivered' and status != 'Delivered':
                raise ValidationError(
                    "Đơn hàng này đã giao thành công (Delivered), không thể chuyển sang trạng thái khác!")
        return status


# ==========================================================================
# CẤU HÌNH CÁC BẢNG NHÚNG TRONG CHI TIẾT (INLINE)
# ==========================================================================
class SpecificationInline(admin.TabularInline):
    model = ProductSpecification
    extra = 1


class ReviewInline(admin.TabularInline):
    model = Review
    extra = 0
    readonly_fields = ('user', 'rating', 'content', 'created_at')


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    raw_id_fields = ['product']
    extra = 0


# ==========================================================================
# ĐĂNG KÝ VÀ TỐI ƯU CÁC MODEL VỚI ADMIN TRÌNH BÀY ĐÚNG ĐẮN CÁC TRƯỜNG DB
# ==========================================================================
@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ['name', 'slug']
    prepopulated_fields = {'slug': ('name',)}


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ['name', 'category', 'price', 'stock', 'is_new']
    list_editable = ['price', 'stock', 'is_new']
    list_filter = ['category', 'is_new', 'created_at']
    search_fields = ['name', 'description']
    prepopulated_fields = {'slug': ('name',)}
    inlines = [SpecificationInline, ReviewInline]
    formfield_overrides = {
        models.TextField: {'widget': CKEditorWidget()},
    }


# 1. Khai báo form để chuyển trường Đúng/Sai (paid) thành dạng Select dropdown
class OrderChangelistForm(forms.ModelForm):
    class Meta:
        model = Order
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'paid' in self.fields:
            self.fields['paid'].widget = forms.Select(choices=[
                (True, 'Đã thanh toán'),
                (False, 'Chưa thanh toán')
            ])


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_filter = (QuarterListFilter, 'status', 'created_at')  # Thêm QuarterListFilter vào đây
    # 1. PHÂN TRANG: Giới hạn hiển thị đúng 10 đơn mỗi trang để thanh phân trang xuất hiện
    list_per_page = 10

    # 2. SẮP XẾP: ID chạy từ nhỏ đến lớn (1, 2, 3...)
    ordering = ['id']

    def get_changelist_form(self, request, **kwargs):
        return OrderChangelistForm

    # Định nghĩa hàm hiển thị ngày đặt
    def hien_thi_ngay_dat(self, obj):
        return obj.created_at.strftime("%d/%m/%Y %H:%M") if obj.created_at else "-"

    hien_thi_ngay_dat.short_description = 'NGÀY ĐẶT'
    hien_thi_ngay_dat.admin_order_field = 'created_at'

    # Định nghĩa hàm hiển thị tổng tiền
    def total_cost_display(self, obj):
        if hasattr(obj, 'get_total_cost'):
            cost = obj.get_total_cost
        elif hasattr(obj, 'total_cost'):
            cost = obj.total_cost
        else:
            cost = 0

        if callable(cost):
            cost = cost()

        return f"{cost:,.0f} đ" if cost else "0 đ"

    total_cost_display.short_description = 'TỔNG TIỀN'

    # 🎯 KHU VỰC ÉP ĐỒNG MÀU DROPDOWN VÀ BỎ NÚT LƯU TUYỆT ĐỐI
    def hien_thi_payment_method(self, obj):
        return format_html(
            '<div style="text-align: center; width: 100%; display: block; font-weight: 500; color: #333;">{}</div>'
            '<style>'
            '    /* 🎨 Ép toàn bộ các ô chọn select trên bảng ĐỒNG MÀU TRẮNG, BO GÓC, VIỀN XÁM NHẠT Y HỆT NHAU */'
            '    #result_list select, '
            '    #result_list td select, '
            '    #result_list tr select {{'
            '        color: #333333 !important;'
            '        font-weight: 500 !important;'
            '        font-family: inherit !important;'
            '        border: 1px solid #ced4da !important;'
            '        border-radius: 6px !important;'
            '        padding: 6px 24px 6px 12px !important;'
            '        background-color: #ffffff !important;'
            '        font-size: 14px !important;'
            '        height: 35px !important;'
            '        line-height: 1.5 !important;'
            '        box-shadow: none !important;'
            '        appearance: select !important;'
            '        -webkit-appearance: select !important;'
            '        display: inline-block !important;'
            '        vertical-align: middle !important;'
            '    }}'
            '    '
            '    /* ❌ Xóa sổ triệt để thanh submit chứa nút "Lưu lại" ở dưới cùng trang */'
            '    .submit-row, '
            '    div.submit-row, '
            '    #changelist-form .submit-row, '
            '    footer .submit-row, '
            '    .paginator + .submit-row {{'
            '        display: none !important;'
            '        visibility: hidden !important;'
            '        height: 0 !important;'
            '        padding: 0 !important;'
            '        margin: 0 !important;'
            '    }}'
            '</style>'
            '<script>'
            '    /* ⚡ Tự động click nút lưu ngầm ngay khi thay đổi giá trị của bất kỳ ô select nào */'
            '    document.addEventListener("change", function(e) {{'
            '        if (e.target && e.target.tagName === "SELECT" && e.target.name.startsWith("form-")) {{'
            '            const saveBtn = document.querySelector("button[name=\'_save\']") || document.querySelector("input[name=\'_save\']");'
            '            if (saveBtn) saveBtn.click();'
            '        }}'
            '    }});'
            '</script>',
            obj.payment_method
        )

    hien_thi_payment_method.short_description = 'HÌNH THỨC THANH TOÁN'
    hien_thi_payment_method.admin_order_field = 'payment_method'

    # Cấu hình danh sách các cột trên bảng hiển thị
    list_display = [
        'id', 'user', 'full_name', 'phone',
        'hien_thi_payment_method',
        'status',
        'paid',
        'total_cost_display',
        'hien_thi_ngay_dat'
    ]

    # Cho phép chỉnh sửa trực tiếp cả 2 trường ngay trên lưới
    list_editable = ['status', 'paid']
    list_filter = [StatusGroupFilter, 'paid', 'payment_method', 'created_at']
    search_fields = ['full_name', 'email', 'phone', 'address']
    inlines = [OrderItemInline]

    change_list_template = 'admin/order_changelist.html'

    def save_model(self, request, obj, form, change):
        original_status = None
        if change and obj.pk:
            original_status = Order.objects.filter(pk=obj.pk).values_list('status', flat=True).first()
            if original_status == 'Delivered' and obj.status != 'Delivered':
                messages.error(request,
                               f"Không thể lưu! Đơn hàng #{obj.id} đã hoàn thành (Delivered) và hệ thống đã khóa cứng.")
                return
        super().save_model(request, obj, form, change)
        if obj.status == 'Canceled' and original_status != 'Canceled':
            restore_order_stock(obj.pk)

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}

        # 1. Hứng các param thực tế đang chạy trên URL từ thanh filter HTML
        filter_type = request.GET.get('filter_type', 'all')
        start_date_str = request.GET.get('start_date', '')
        end_date_str = request.GET.get('end_date', '')

        # Nhận tham số Quý và Năm từ Dropdown giao diện gửi về
        dash_quarter = request.GET.get('dash_quarter', '')
        dash_year = request.GET.get('dash_year', '')

        dash_filters_order = {}
        dash_filters_order_item = {}
        now = timezone.now()

        # Tạo danh sách các năm hiển thị lên dropdown (Từ 2024 đến năm hiện tại + 1)
        available_years = list(range(2024, now.year + 2))

        # ==========================================================================
        # 2. XỬ LÝ QUY TẮC LỌC THỜI GIAN THEO THỨ TỰ ƯU TIÊN
        # ==========================================================================
        try:
            # 🔥 ƯU TIÊN 1: Nếu chọn khoảng ngày thủ công (Từ ngày ... đến ngày ...)
            if start_date_str and end_date_str:
                start_date = parse_date(start_date_str)
                end_date = parse_date(end_date_str)
                if start_date and end_date:
                    dash_filters_order['created_at__date__range'] = [start_date, end_date]
                    dash_filters_order_item['order__created_at__date__range'] = [start_date, end_date]
                    filter_type = 'custom'

            # ⚡ ƯU TIÊN 2: Nếu có chọn Năm đích danh từ dropdown công cụ
            elif dash_year:
                # Làm sạch chuỗi trước khi ép kiểu để tránh lỗi cache dấu chấm
                clean_year = str(dash_year).replace('.', '').replace(',', '')
                chosen_year = int(clean_year)

                if dash_quarter:
                    chosen_quarter = int(dash_quarter)
                    # Tính toán danh sách tháng trong quý
                    months_of_quarter = list(range((chosen_quarter - 1) * 3 + 1, chosen_quarter * 3 + 1))

                    dash_filters_order['created_at__year'] = chosen_year
                    dash_filters_order['created_at__month__in'] = months_of_quarter
                    dash_filters_order_item['order__created_at__year'] = chosen_year
                    dash_filters_order_item['order__created_at__month__in'] = months_of_quarter
                else:
                    dash_filters_order['created_at__year'] = chosen_year
                    dash_filters_order_item['order__created_at__year'] = chosen_year

                filter_type = 'custom'

            # ⏱️ ƯU TIÊN 3: Tính tự động theo các nút bấm nhanh cũ nếu dropdown trống
            elif filter_type and filter_type != 'all':
                if filter_type == 'day':
                    dash_filters_order['created_at__date'] = now.date()
                    dash_filters_order_item['order__created_at__date'] = now.date()

                elif filter_type == 'month':
                    dash_filters_order['created_at__year'] = now.year
                    dash_filters_order['created_at__month'] = now.month
                    dash_filters_order_item['order__created_at__year'] = now.year
                    dash_filters_order_item['order__created_at__month'] = now.month

                elif filter_type == 'quarter':
                    current_quarter = (now.month - 1) // 3 + 1
                    months_of_quarter = list(range((current_quarter - 1) * 3 + 1, current_quarter * 3 + 1))
                    dash_filters_order['created_at__year'] = now.year
                    dash_filters_order['created_at__month__in'] = months_of_quarter
                    dash_filters_order_item['order__created_at__year'] = now.year
                    dash_filters_order_item['order__created_at__month__in'] = months_of_quarter

                elif filter_type == 'year':
                    dash_filters_order['created_at__year'] = now.year
                    dash_filters_order_item['order__created_at__year'] = now.year

        except Exception:
            # Nếu có bất kỳ lỗi tính toán ngày tháng nào xảy ra, xóa bỏ filter lỗi để tránh sập trang
            dash_filters_order = {}
            dash_filters_order_item = {}

        # Truyền dữ liệu ngược lại Context để giữ trạng thái đã chọn trên giao diện UI
        extra_context.update({
            'filter_type': filter_type,
            'start_date': start_date_str,
            'end_date': end_date_str,
            'selected_quarter': dash_quarter,
            'selected_year': str(dash_year).replace('.', '').replace(',', '') if dash_year else '',
            'available_years': available_years,
        })

        # ==========================================================================
        # 3. TIẾN HÀNH TÍNH TOÁN SỐ LIỆU DASHBOARD (BỌC TRY CẨN THẬN)
        # ==========================================================================
        try:
            revenue_data = OrderItem.objects.filter(order__paid=True, **dash_filters_order_item).aggregate(
                total=Sum(F('price') * F('quantity'))
            )
            total_revenue = revenue_data['total'] or 0
            extra_context['total_revenue'] = "{:,.0f}".format(total_revenue).replace(",", ".")
            extra_context['total_orders'] = Order.objects.filter(**dash_filters_order).count()
            extra_context['pending_orders'] = Order.objects.filter(status='Pending', **dash_filters_order).count()
            extra_context['cancelled_orders'] = Order.objects.filter(status='Canceled', **dash_filters_order).count()
        except Exception:
            # Dự phòng nếu DB xung đột query thời gian
            extra_context['total_revenue'] = "0"
            extra_context['total_orders'] = 0
            extra_context['pending_orders'] = 0
            extra_context['cancelled_orders'] = 0

        extra_context['total_users'] = User.objects.filter(is_superuser=False, is_staff=False).count()

        # Thống kê tỷ lệ hủy đơn
        total_cnt = extra_context.get('total_orders', 0)
        cancelled_cnt = extra_context.get('cancelled_orders', 0)
        if total_cnt > 0:
            extra_context['cancelled_rate'] = round((cancelled_cnt / total_cnt) * 100, 1)
        else:
            extra_context['cancelled_rate'] = 0

        # Trả về kết quả cho lớp cha xử lý render bảng dữ liệu phía dưới
        return super().changelist_view(request, extra_context=extra_context)

    def get_queryset(self, request):
        # 1. Lấy queryset gốc
        qs = super().get_queryset(request)

        # 2. Lấy tất cả các kiểu tham số bộ lọc có thể xuất hiện trên URL
        status_exact = request.GET.get('status__exact')
        status_group = request.GET.get('status_group')
        paid_filter = request.GET.get('paid__exact')

        # THÀNH PHẦN XỬ LÝ URL CŨ (?status__exact=...) NẾU TRÌNH DUYỆT CÒN LƯU CACHE
        if status_exact:
            status_lower = status_exact.lower()
            if status_lower in ['completed', 'delivered', 'processing', 'shipped']:
                return super().get_queryset(request).filter(status__in=['Processing', 'Shipped', 'Delivered'])
            elif status_lower in ['cancelled', 'canceled']:
                return super().get_queryset(request).filter(status='Canceled')
            elif status_lower == 'pending':
                return super().get_queryset(request).filter(status='Pending')

        # THÀNH PHẦN XỬ LÝ URL MỚI (?status_group=...) KHI BẤM BỘ LỌC BÊN PHẢI
        if status_group == 'confirmed':
            return super().get_queryset(request).filter(status__in=['Processing', 'Shipped', 'Delivered'])
        elif status_group == 'pending':
            return super().get_queryset(request).filter(status='Pending')
        elif status_group == 'canceled':
            return super().get_queryset(request).filter(status='Canceled')

        # 3. Logic ẩn đơn hủy khi lọc "Chưa thanh toán" (paid__exact=0)
        if paid_filter == '0' and not status_group and not status_exact:
            qs = qs.exclude(status='Canceled')

        return qs

# @admin.register(TradeInDevice)
#class TradeInDeviceAdmin(admin.ModelAdmin):
#    list_display = ('name', 'brand', 'base_price')
#    search_fields = ('name', 'brand')
#    list_editable = ('base_price',)


# @admin.register(TradeInRequest)
# class TradeInRequestAdmin(admin.ModelAdmin):
#    list_display = ('cust_name', 'cust_phone', 'device', 'estimated_price', 'status', 'created_at')
#    list_filter = ('status', 'created_at')
#    search_fields = ('cust_name', 'cust_phone')
#    list_editable = ('status',)


# @admin.register(News)
# class NewsAdmin(admin.ModelAdmin):
#     list_display = ('title', 'created_at')
#     search_fields = ('title',)


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ('name', 'icon')
    search_fields = ('name',)

@admin.register(ArticleCategory)
class ArticleCategoryAdmin(admin.ModelAdmin):
    list_display = ['name', 'slug']
    prepopulated_fields = {'slug': ('name',)} # Tự động điền slug khi gõ tên danh mục

@admin.register(Article)
class ArticleAdmin(admin.ModelAdmin):
    list_display = ['title', 'category', 'is_featured', 'created_at', 'views']
    list_filter = ['is_featured', 'category', 'created_at']
    search_fields = ['title', 'summary', 'content']
    prepopulated_fields = {'slug': ('title',)} # Tự động điền slug khi gõ tiêu đề

# Bổ sung vào cuối file admin.py

# @admin.register(TradeInDevice)
# class TradeInDeviceAdmin(admin.ModelAdmin):
#     list_display = ('name', 'brand', 'base_price')
#     search_fields = ('name', 'brand')
#     list_editable = ('base_price',)


# @admin.register(TradeInRequest)
# class TradeInRequestAdmin(admin.ModelAdmin):
#     list_display = ('cust_name', 'cust_phone', 'device', 'estimated_price', 'status', 'created_at')
#     list_filter = ('status', 'created_at')
#     search_fields = ('cust_name', 'cust_phone')
#     list_editable = ('status',)


@admin.register(News)
class NewsAdmin(admin.ModelAdmin):
    list_display = ('title', 'created_at')
    search_fields = ('title',)


@admin.register(Coupon)
class CouponAdmin(admin.ModelAdmin):
    list_display = ['code', 'campaign_name', 'discount_percent', 'discount_amount', 'min_order_amount', 'max_uses',
                    'used_count', 'active']
    list_filter = ['active', 'campaign_name', 'valid_from', 'valid_to', 'is_for_new_user_only']
    search_fields = ['code', 'campaign_name']

    # Giao diện chọn user dạng kéo qua kéo lại cực kỳ trực quan và tiện lợi
    filter_horizontal = ['allowed_users', 'excluded_users']

@admin.register(ProductBundle)
class ProductBundleAdmin(admin.ModelAdmin):
    list_display = ('main_product', 'bundled_product', 'discount_amount', 'active')
    list_filter = ('active',)
    search_fields = ('main_product__name', 'bundled_product__name')


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ('product', 'user', 'rating', 'short_content', 'is_approved', 'created_at')
    list_filter = ('rating', 'is_approved', 'created_at')
    search_fields = ('user__username', 'product__name', 'content')
    list_editable = ('is_approved',)

    def short_content(self, obj):
        return obj.content[:50] + '...' if len(obj.content) > 50 else obj.content

    short_content.short_description = "Nội dung bình luận"

@admin.register(NewsletterSubscriber)
class NewsletterSubscriberAdmin(admin.ModelAdmin):
    list_display = ('email', 'user', 'is_active', 'created_at')
    list_filter = ('is_active', 'created_at')
    search_fields = ('email', 'user__username')