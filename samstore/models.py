from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from django.core.exceptions import ValidationError
from ckeditor_uploader.fields import RichTextUploadingField
import uuid
from django.conf import settings
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
import datetime

# 1. Bảng Danh mục sản phẩm
class Category(models.Model):
    name = models.CharField(max_length=100, verbose_name="Tên danh mục")
    slug = models.SlugField(max_length=100, unique=True, help_text="Đường dẫn thân thiện (vd: dien-thoai)")

    class Meta:
        verbose_name = "Danh mục sản phẩm"
        verbose_name_plural = "Danh mục sản phẩm"

    def __str__(self):
        return self.name


# 2. Bảng Sản phẩm
class Product(models.Model):
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name='products', verbose_name="Danh mục")
    name = models.CharField(max_length=200, verbose_name="Tên sản phẩm")
    slug = models.SlugField(max_length=200, unique=True)
    price = models.DecimalField(max_digits=12, decimal_places=0, verbose_name="Giá bán (VNĐ)")
    old_price = models.DecimalField(max_digits=12, decimal_places=0, null=True, blank=True, verbose_name="Giá cũ")
    image = models.ImageField(upload_to='products/', null=True, blank=True, verbose_name="Hình ảnh sản phẩm")
    description = models.TextField(blank=True, verbose_name="Mô tả chi tiết")
    is_new = models.BooleanField(default=True, verbose_name="Gắn nhãn 'Mới'")
    stock = models.IntegerField(default=10, verbose_name="Số lượng tồn kho")
    view_count = models.IntegerField(default=0, verbose_name="Lượt xem")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Sản phẩm"
        verbose_name_plural = "Sản phẩm"

    @property
    def formatted_price(self):
        if self.price:
            return "{:,.0f}".format(self.price).replace(',', '.')
        return "0"


# 3. Bảng Đơn hàng
class Order(models.Model):
    PAYMENT_METHODS = (
        ('COD', 'Thanh toán khi nhận hàng (COD)'),
        ('BANK', 'Chuyển khoản ngân hàng'),
        ('BANK_TRANSFER', 'Chuyển khoản ngân hàng'),
    )
    STATUS_CHOICES = (
        ('Pending', 'Chờ xử lý'),
        ('Processing', 'Đang chuẩn bị hàng'),
        ('Shipped', 'Đang giao hàng'),
        ('Delivered', 'Đã giao thành công'),
        ('Canceled', 'Đã hủy'),
    )

    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Tài khoản")
    full_name = models.CharField(max_length=100, verbose_name="Họ và tên")
    email = models.EmailField(verbose_name="Email")
    phone = models.CharField(max_length=20, verbose_name="Số điện thoại")
    address = models.CharField(max_length=250, verbose_name="Địa chỉ giao hàng")
    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHODS, default='COD',
                                      verbose_name="Hình thức TT")
    total_price = models.DecimalField(max_digits=12, decimal_places=0, default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Pending', verbose_name="Trạng thái đơn")
    paid = models.BooleanField(default=False, verbose_name="Trạng thái thanh toán")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Ngày đặt")
    # Thêm vào trong class Order(models.Model):
    coupon_code = models.CharField(max_length=50, blank=True, null=True, verbose_name="Mã giảm giá")
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Số tiền được giảm")
    stock_restored = models.BooleanField(default=False, verbose_name="Đã hoàn tồn kho")

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Đơn hàng"
        verbose_name_plural = "Đơn hàng"

    def __str__(self):
        return f'Đơn hàng {self.id} - {self.full_name}'

    @property
    def get_total_cost(self):
        return sum(item.get_cost() for item in self.items.all())

    # === BỔ SUNG: HỖ TRỢ THANH TOÁN LẠI (RETRY PAYMENT TRONG 15 PHÚT) ===
    def is_retry_eligible(self):
        """Kiểm tra đơn hàng chưa thanh toán và còn trong vòng 15 phút"""
        if self.paid or self.status in ['Canceled', 'Cancelled', 'Delivered', 'Completed']:
            return False

        # Tính thời gian đã trôi qua
        now = timezone.now()
        elapsed_seconds = (now - self.created_at).total_seconds()

        # 15 phút = 900 giây
        return elapsed_seconds < 900

    def remaining_retry_seconds(self):
        """Trả về số giây còn lại để đếm ngược ở Frontend"""
        now = timezone.now()
        elapsed_seconds = (now - self.created_at).total_seconds()
        remaining = 900 - elapsed_seconds
        return max(0, int(remaining))

# 4. Bảng Chi tiết đơn hàng
class OrderItem(models.Model):
    order = models.ForeignKey(Order, related_name='items', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, verbose_name="Sản phẩm")
    price = models.DecimalField(max_digits=12, decimal_places=0, verbose_name="Giá lúc mua")
    quantity = models.PositiveIntegerField(default=1, verbose_name="Số lượng")

    def __str__(self):
        return str(self.id)

    def get_cost(self):
        return self.price * self.quantity

    @property
    def formatted_price(self):
        return "{:,.0f}".format(self.price).replace(',', '.')

    @property
    def formatted_cost(self):
        return "{:,.0f}".format(self.get_cost()).replace(',', '.')


# Danh sách từ khóa thô tục cơ bản để lọc (sếp có thể bổ sung thêm tùy ý)
PROFANITY_WORDS = ['dm', 'vcl', 'vl', 'cc', 'cmm', 'đcm', 'đm', 'cụ mày', 'mả mẹ']


def filter_profanity(text):
    if not text:
        return text
    filtered_text = text
    words = text.split()
    for word in words:
        if word.lower() in [p.lower() for p in PROFANITY_WORDS]:
            filtered_text = filtered_text.replace(word, '***')
    return filtered_text


# 5. Bảng Bình luận & Đánh giá (Đã nâng cấp hỗ trợ Media & Kiểm duyệt)
class Review(models.Model):
    product = models.ForeignKey(Product, related_name='reviews', on_delete=models.CASCADE, verbose_name="Sản phẩm")
    user = models.ForeignKey(User, on_delete=models.CASCADE, verbose_name="Người dùng")
    content = models.TextField(verbose_name="Nội dung bình luận")
    rating = models.IntegerField(default=5, verbose_name="Số sao đánh giá")

    # 🔥 BỔ SUNG CHO TÍNH NĂNG #3
    image = models.ImageField(upload_to='reviews/images/', blank=True, null=True, verbose_name="Ảnh đính kèm")
    video = models.FileField(upload_to='reviews/videos/', blank=True, null=True, verbose_name="Video đính kèm")
    is_approved = models.BooleanField(default=True, verbose_name="Đã duyệt hiển thị")

    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Ngày bình luận")

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Bình luận & Đánh giá"
        verbose_name_plural = "Bình luận & Đánh giá"

    def save(self, *args, **kwargs):
        # Tự động lọc từ ngữ thô tục trước khi lưu vào database
        self.content = filter_profanity(self.content)
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.user.username} đánh giá {self.product.name} ({self.rating} sao)'


class ProductSpecification(models.Model):
    SPEC_NAME_CHOICES = [
        # Dành cho Điện thoại / Tablet (Giữ nguyên của sếp)
        ('RAM', 'Dung lượng RAM'),
        ('ROM', 'Bộ nhớ trong (ROM)'),
        ('SCREEN', 'Màn hình'),
        ('CHIP', 'Bộ vi xử lý (CPU)'),
        ('BATTERY', 'Dung lượng Pin'),

        # BỔ SUNG MỚI CHO ĐỒNG HỒ (WATCH)
        ('SIZE', 'Kích thước mặt đồng hồ (vd: 40mm, 44mm)'),
        ('CONNECT', 'Kết nối (vd: Bluetooth, LTE)'),

        # BỔ SUNG MỚI CHO TAI NGHE (BUDS)
        ('ANC', 'Chống ồn chủ động (vd: Có, Không)'),

        # BỔ SUNG MỚI CHO PHỤ KIỆN
        ('TYPE', 'Loại phụ kiện (vd: Ốp lưng, Củ sạc, Cáp sạc, Sạc dự phòng)'),
    ]

    product = models.ForeignKey(Product, related_name='specifications', on_delete=models.CASCADE)
    name = models.CharField(max_length=255, choices=SPEC_NAME_CHOICES, verbose_name="Tên thông số")
    value = models.CharField(max_length=255, verbose_name="Giá trị")

    class Meta:
        verbose_name = "Thông số kỹ thuật"
        verbose_name_plural = "Các thông số kỹ thuật"

    def __str__(self):
        return f"{self.product.name} - {self.name}: {self.value}"


# --- TÍNH NĂNG THU CŨ ĐỔI MỚI ---
class TradeInDevice(models.Model):
    name = models.CharField(max_length=255, verbose_name="Tên máy cũ (VD: S21 Ultra)")
    brand = models.CharField(max_length=100, default="Samsung", verbose_name="Hãng")
    base_price = models.DecimalField(max_digits=12, decimal_places=0, verbose_name="Giá thu mua tối đa")

    def __str__(self):
        return f"{self.brand} - {self.name}"


class TradeInRequest(models.Model):
    STATUS_CHOICES = [('Pending', 'Đang chờ'), ('Processed', 'Đã liên hệ'), ('Done', 'Hoàn tất')]
    device = models.ForeignKey(TradeInDevice, on_delete=models.CASCADE, verbose_name="Máy thu mua")
    condition = models.CharField(max_length=100, verbose_name="Tình trạng")
    estimated_price = models.DecimalField(max_digits=12, decimal_places=0, verbose_name="Giá dự kiến")
    cust_name = models.CharField(max_length=200, verbose_name="Tên khách hàng")
    cust_phone = models.CharField(max_length=15, verbose_name="Số điện thoại")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Pending')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Yêu cầu từ {self.cust_name} - {self.device.name}"

# 6. Bảng Tin tức
class News(models.Model):
    title = models.CharField(max_length=255, verbose_name="Tiêu đề tin")
    image = models.ImageField(upload_to='news/', verbose_name="Ảnh minh họa")
    summary = models.TextField(verbose_name="Tóm tắt ngắn")
    content = models.TextField(verbose_name="Nội dung chi tiết")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Ngày đăng")

    class Meta:
        verbose_name = "Tin tức"
        verbose_name_plural = "Tin tức"

    def __str__(self):
        return self.title

# 7. Bảng Dịch vụ
class Service(models.Model):
    name = models.CharField(max_length=255, verbose_name="Tên dịch vụ")
    icon = models.CharField(max_length=50, help_text="Tên icon FontAwesome (vd: fa-shuttle-space)", verbose_name="Icon hiển thị")
    description = models.TextField(verbose_name="Mô tả dịch vụ")

    class Meta:
        verbose_name = "Dịch vụ"
        verbose_name_plural = "Dịch vụ"

    def __str__(self):
        return self.name

class ArticleCategory(models.Model):
    name = models.CharField(max_length=100, verbose_name="Tên danh mục")
    slug = models.SlugField(unique=True, max_length=100)

    def __str__(self):
        return self.name

    # --- THÊM ĐOẠN NÀY VÀO DƯỚI CÙNG MODEL ---
    class Meta:
        verbose_name = "Danh mục bài viết"
        verbose_name_plural = "Danh mục bài viết"  # <-- Django Admin sẽ lấy chữ này để hiện lên Sidebar bên trái

class Article(models.Model):
    category = models.ForeignKey(ArticleCategory, on_delete=models.CASCADE, related_name='articles', verbose_name="Danh mục")
    title = models.CharField(max_length=250, verbose_name="Tiêu đề bài viết")
    slug = models.SlugField(unique=True, max_length=250)
    thumbnail = models.ImageField(upload_to='news_thumbnails/', verbose_name="Ảnh đại diện bài viết")
    summary = models.TextField(verbose_name="Mô tả ngắn/Tóm tắt")
    content = RichTextUploadingField(verbose_name="Nội dung chi tiết bài viết")
    is_featured = models.BooleanField(default=False, verbose_name="Bài viết nổi bật (Đầu trang)")
    created_at = models.DateTimeField(default=timezone.now, verbose_name="Ngày đăng")
    views = models.PositiveIntegerField(default=0, verbose_name="Lượt xem")

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Bài viết"
        verbose_name_plural = "Bài viết"
    def __str__(self):
        return self.title

# 1. Form để lại thông tin khi Offline
class SupportTicket(models.Model):
  STATUS_CHOICES = [
      ('pending', 'Chờ xử lý'),
      ('processing', 'Đang xử lý'),
      ('resolved', 'Đã giải quyết'),
  ]

  full_name = models.CharField(max_length=100, verbose_name='Họ tên')
  phone_number = models.CharField(max_length=15, verbose_name='Số điện thoại')
  email = models.EmailField(blank=True, null=True, verbose_name='Email')
  message = models.TextField(verbose_name='Lời nhắn')
  status = models.CharField(
      max_length=20,
      choices=STATUS_CHOICES,
      default='pending',
      verbose_name='Trạng thái',
  )
  created_at = models.DateTimeField(
      auto_now_add=True, verbose_name='Ngày gửi'
  )

  class Meta:
    ordering = ['-created_at']

  def __str__(self):
    return f'{self.full_name} - {self.phone_number}'


# 2. Bảng Phòng Chat Realtime
class ChatRoom(models.Model):
  room_id = models.CharField(
      max_length=100, unique=True, default=uuid.uuid4, editable=False
  )
  customer_name = models.CharField(
      max_length=100,
      default='Khách vãng lai',
      verbose_name='Tên khách hàng',
  )
  is_active = models.BooleanField(default=True, verbose_name='Đang hoạt động')
  staff_assigned = models.BooleanField(
      default=False, verbose_name='Nhân viên đã tiếp nhận'
  )
  created_at = models.DateTimeField(
      auto_now_add=True, verbose_name='Thời gian tạo'
  )

  def __str__(self):
    return f'Phòng {self.room_id[:8]} - {self.customer_name}'


# 3. Bảng Tin Nhắn Chat
class ChatMessage(models.Model):
  room = models.ForeignKey(
      ChatRoom, on_delete=models.CASCADE, related_name='messages'
  )
  sender_name = models.CharField(max_length=100)
  is_staff = models.BooleanField(default=False)  # True nếu là CSKH gửi
  message = models.TextField()
  timestamp = models.DateTimeField(auto_now_add=True)
  products = models.JSONField(default=list, blank=True, null=True)

  class Meta:
    ordering = ['timestamp']

# 2. Thêm Model UserProfile này vào cuối file models.py
class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile', verbose_name="Tài khoản")
    phone_number = models.CharField(max_length=20, blank=True, null=True, verbose_name="Số điện thoại")
    address = models.CharField(max_length=250, blank=True, null=True, verbose_name="Địa chỉ giao hàng")

    class Meta:
        verbose_name = "Hồ sơ người dùng"
        verbose_name_plural = "Hồ sơ người dùng"

    def __str__(self):
        return f"Hồ sơ của {self.user.username}"


# Signal tự động khởi tạo UserProfile khi có User mới đăng ký
@receiver(post_save, sender=User)
def create_or_save_user_profile(sender, instance, created, **kwargs):
    if created:
        UserProfile.objects.create(user=instance)
    else:
        UserProfile.objects.get_or_create(user=instance)


class Coupon(models.Model):
    code = models.CharField(max_length=50, unique=True, verbose_name="Mã giảm giá")
    campaign_name = models.CharField(max_length=150, blank=True, null=True,
                                     verbose_name="Tên chiến dịch (VD: Siêu Sale 12.12)")

    discount_percent = models.PositiveIntegerField(help_text="Phần trăm giảm (ví dụ: nhập 10 để giảm 10%)", null=True,
                                                   blank=True, verbose_name="Phần trăm giảm (%)")
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2,
                                          help_text="Hoặc giảm số tiền trực tiếp (VNĐ)", null=True, blank=True,
                                          verbose_name="Số tiền giảm (VNĐ)")
    min_order_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0,
                                           verbose_name="Giá trị đơn hàng tối thiểu")

    valid_from = models.DateTimeField(verbose_name="Hiệu lực từ")
    valid_to = models.DateTimeField(verbose_name="Hết hạn vào")
    active = models.BooleanField(default=True, verbose_name="Đang kích hoạt")

    # 🔥 GIỚI HẠN LƯỢT DÙNG VÀ ĐỐI TƯỢNG ÁP DỤNG
    max_uses = models.PositiveIntegerField(default=100, verbose_name="Lượt sử dụng tối đa")
    used_count = models.PositiveIntegerField(default=0, verbose_name="Đã sử dụng")
    is_for_new_user_only = models.BooleanField(default=False, verbose_name="Chỉ áp dụng cho khách hàng mới")

    # 🔥 BỔ SUNG: GÁN RIÊNG CHO TÀI KHOẢN (CHO PHÉP HOẶC LOẠI TRỪ)
    allowed_users = models.ManyToManyField(User, blank=True, related_name='allowed_coupons',
                                           verbose_name="Chỉ định tài khoản được dùng (Để trống nếu cho tất cả)")
    excluded_users = models.ManyToManyField(User, blank=True, related_name='excluded_coupons',
                                            verbose_name="Tài khoản bị loại trừ (Không được dùng)")

    def __str__(self):
        return f"{self.code} - {self.campaign_name or 'Chung'}"

    def is_valid(self, order_total, user=None):
        now = timezone.now()
        # 1. Kiểm tra trạng thái kích hoạt và thời gian
        if not self.active or not (self.valid_from <= now <= self.valid_to):
            return False

        # 2. Kiểm tra giá trị đơn hàng tối thiểu
        if order_total < self.min_order_amount:
            return False

        # 3. Kiểm tra lượt sử dụng tối đa
        if self.used_count >= self.max_uses:
            return False

        # 4. Kiểm tra điều kiện khách hàng mới
        if self.is_for_new_user_only and user and user.is_authenticated:
            from .models import Order
            if Order.objects.filter(user=user).exists():
                return False

        # 5. 🔥 KIỂM TRA PHÂN QUYỀN TÀI KHOẢN ĐÚNG LOGIC
        if user and user.is_authenticated:
            # Nếu có danh sách bị loại trừ -> User nằm trong đây thì chặn ngay
            if self.excluded_users.filter(id=user.id).exists():
                return False

            # Nếu có cấu hình danh sách chỉ định (allowed_users)
            if self.allowed_users.exists():
                # Bắt buộc user phải có mặt trong danh sách này mới được xài
                if not self.allowed_users.filter(id=user.id).exists():
                    return False

        return True

class StoreSetting(models.Model):
    low_stock_threshold = models.IntegerField(default=5, verbose_name="Ngưỡng cảnh báo tồn kho")

    def save(self, *args, **kwargs):
        self.pk = 1  # Đảm bảo luôn chỉ có 1 bản ghi duy nhất trong bảng
        super().save(*args, **kwargs)

    @classmethod
    def get_setting(cls):
        obj, created = cls.objects.get_or_create(pk=1, defaults={'low_stock_threshold': 5})
        return obj

class Notification(models.Model):
    title = models.CharField(max_length=255, verbose_name="Tiêu đề")
    message = models.TextField(verbose_name="Nội dung")
    order_id = models.IntegerField(null=True, blank=True, verbose_name="Mã đơn hàng")
    is_read = models.BooleanField(default=False, verbose_name="Đã đọc")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Thời gian tạo")

    def __str__(self):
        return f"Thông báo đơn #{self.order_id} - {self.created_at.strftime('%H:%M %d/%m')}"

class Address(models.Model):
    ADDRESS_TYPES = (
        ('HOME', 'Nhà Riêng'),
        ('OFFICE', 'Văn Phòng / Cơ Quan'),
        ('OTHER', 'Khác'),
    )

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='addresses')
    full_name = models.CharField(max_length=100, verbose_name="Họ tên người nhận")
    phone = models.CharField(max_length=15, verbose_name="Số điện thoại")
    street_address = models.CharField(max_length=255, verbose_name="Địa chỉ chi tiết (Số nhà, đường)")
    city = models.CharField(max_length=100, verbose_name="Tỉnh / Thành phố", default="TP. Hồ Chí Minh")
    district = models.CharField(max_length=100, verbose_name="Quận / Huyện", blank=True, null=True)
    address_type = models.CharField(max_length=10, choices=ADDRESS_TYPES, default='HOME')
    is_default = models.BooleanField(default=False, verbose_name="Địa chỉ mặc định")
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        # Nếu đặt là mặc định, hủy mặc định của các địa chỉ khác
        if self.is_default:
            Address.objects.filter(user=self.user, is_default=True).exclude(id=self.id).update(is_default=False)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.full_name} - {self.phone} ({self.street_address}, {self.district}, {self.city})"

class ProductBundle(models.Model):
    main_product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='main_bundles', verbose_name="Sản phẩm chính")
    bundled_product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='bundled_in', verbose_name="Sản phẩm mua kèm")
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Số tiền giảm thêm (VNĐ)")
    active = models.BooleanField(default=True, verbose_name="Đang áp dụng")

    def __str__(self):
        return f"Combo: {self.main_product.name} + {self.bundled_product.name} (Giảm {self.discount_amount:,.0f}đ)"

class NewsletterSubscriber(models.Model):
    email = models.EmailField(unique=True, verbose_name="Email đăng ký nhận tin")
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='newsletter_subscriptions',
        verbose_name="Tài khoản liên kết"
    )
    is_active = models.BooleanField(default=True, verbose_name="Đang nhận tin")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Ngày đăng ký")

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Người đăng ký nhận tin"
        verbose_name_plural = "Người đăng ký nhận tin"

    def __str__(self):
        return self.email

class NewsletterCouponDispatch(models.Model):
    subscriber = models.ForeignKey(
        NewsletterSubscriber,
        on_delete=models.CASCADE,
        related_name='coupon_dispatches',
        verbose_name="Người nhận"
    )
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='received_newsletter_coupons',
        verbose_name="Tài khoản nhận thông báo"
    )
    coupon = models.ForeignKey(
        Coupon,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='newsletter_dispatches',
        verbose_name="Mã Coupon"
    )
    coupon_code = models.CharField(max_length=50, verbose_name="Mã giảm giá")
    custom_message = models.TextField(blank=True, verbose_name="Lời nhắn kèm theo")
    sent_via_email = models.BooleanField(default=False, verbose_name="Đã gửi Email")
    sent_via_web = models.BooleanField(default=False, verbose_name="Đã gửi Thông báo web")
    is_read = models.BooleanField(default=False, verbose_name="Khách đã đọc thông báo")
    sent_at = models.DateTimeField(auto_now_add=True, verbose_name="Thời gian gửi")

    class Meta:
        ordering = ['-sent_at']
        verbose_name = "Lịch sử gửi Coupon nhận tin"
        verbose_name_plural = "Lịch sử gửi Coupon nhận tin"

    def __str__(self):
        return f"{self.coupon_code} -> {self.subscriber.email}"
