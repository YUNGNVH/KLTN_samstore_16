from decimal import Decimal
from django.conf import settings
from .models import Product


class Cart(object):
    def __init__(self, request):
        """Khởi tạo giỏ hàng từ Session"""
        self.session = request.session
        cart = self.session.get('cart')
        if not cart:
            cart = self.session['cart'] = {}
        self.cart = cart

    def add(self, product, quantity=1):
        """Thêm sản phẩm vào giỏ hàng hoặc cập nhật số lượng"""
        product_id = str(product.id)
        if product_id not in self.cart:
            self.cart[product_id] = {'quantity': 0, 'price': str(product.price)}
        else:
            self.cart[product_id]['price'] = str(self.cart[product_id].get('price', product.price))

        self.cart[product_id]['quantity'] += quantity
        self.save()

    def remove(self, product):
        """Xóa sản phẩm khỏi giỏ hàng"""
        product_id = str(product.id)
        if product_id in self.cart:
            del self.cart[product_id]
            self.save()

    def save(self):
        """Đánh dấu session đã thay đổi để Django lưu lại"""
        self.session.modified = True

    def __len__(self):
        """Đếm tổng số lượng sản phẩm trong giỏ"""
        return sum(int(item['quantity']) for item in self.cart.values())

    def __iter__(self):
        """Lặp qua các item trong giỏ hàng và lấy sản phẩm từ database"""
        product_ids = list(self.cart.keys())
        products = {str(p.id): p for p in Product.objects.filter(id__in=product_ids)}

        for pid, raw_item in self.cart.items():
            price_dec = Decimal(str(raw_item['price']))
            qty = int(raw_item['quantity'])
            total_price = price_dec * qty
            yield {
                'product': products.get(str(pid)),
                'price': price_dec,
                'quantity': qty,
                'total_price': total_price,
                'formatted_price': "{:,.0f}".format(price_dec).replace(',', '.'),
                'formatted_total_price': "{:,.0f}".format(total_price).replace(',', '.'),
            }

    def get_total_price(self):
        """Tính tổng tiền toàn bộ giỏ hàng"""
        total = sum(Decimal(str(item['price'])) * int(item['quantity']) for item in self.cart.values())
        return "{:,.0f}".format(total).replace(',', '.')

    def clear(self):
        """Xóa sạch giỏ hàng khỏi session sau khi đặt hàng thành công"""
        if 'cart' in self.session:
            del self.session['cart']
            self.save()