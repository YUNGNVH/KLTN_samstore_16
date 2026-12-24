from django import forms
from .models import Order
from django.contrib.auth.models import User
from django.contrib.auth.forms import UserCreationForm

class OrderCreateForm(forms.ModelForm):
    class Meta:
        model = Order
        # Đã thêm 'payment_method' vào đây
        fields = ['full_name', 'email', 'phone', 'address', 'payment_method']

        # Cấu hình giao diện cho form
        widgets = {
            'full_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nhập họ và tên'}),
            'email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'Nhập email của bạn'}),
            'phone': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nhập số điện thoại'}),
            'address': forms.TextInput(
                attrs={'class': 'form-control', 'placeholder': 'Nhập địa chỉ giao hàng chi tiết'}),
            'payment_method': forms.RadioSelect(attrs={'class': 'form-check-input'})  # Hiển thị dạng nút tròn (Radio)
        }

class CustomRegisterForm(UserCreationForm):
    # Ép buộc người dùng phải nhập email khi đăng ký
    email = forms.EmailField(required=True, label="Địa chỉ Email")

    class Meta:
        model = User
        # Khai báo các trường sẽ hiển thị trên giao diện và lưu vào database
        fields = ['username', 'email']