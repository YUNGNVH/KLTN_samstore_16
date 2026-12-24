from .cart import Cart

def cart_processor(request):
    # Khởi tạo giỏ hàng và "phát sóng" nó đi với tên biến là 'cart'
    return {'cart': Cart(request)}