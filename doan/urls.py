# urls.py
from django.contrib import admin
from django.urls import path, include
from samstore import views
from django.conf import settings
from django.conf.urls.static import static
from django.shortcuts import redirect
from django.contrib.auth import views as auth_views

# --- THÊM CÁC IMPORT CHO 2FA ---
from django_otp.admin import OTPAdminSite
from two_factor.urls import urlpatterns as tf_urls

# 🔒 BẮT BUỘC TOÀN BỘ TRANG DJANGO ADMIN PHẢI XÁC THỰC 2FA
admin.site.__class__ = OTPAdminSite

urlpatterns = [
                  # --- TÍCH HỢP 2FA URLS (Cung cấp các trang /account/login/, /account/two_factor/setup/,...) ---
                  path('', include(tf_urls)),

                  path('admin/samstore/', lambda request: redirect('/admin/')),

                  # --- API CHATBOT & REALTIME CHAT ---
                  path('api/chatbot/', views.chatbot_api, name='chatbot_api'),
                  path('dashboard/chat/', views.admin_chat_dashboard, name='admin_chat_dashboard'),
                  path('dashboard/chat/history/<str:room_id>/', views.get_chat_history, name='get_chat_history'),
                  path('dashboard/chat/reset-bot/', views.reset_room_bot, name='reset_room_bot'),
                  path('dashboard/chat/rooms-status/', views.chat_rooms_status_api, name='chat_rooms_status_api'),
                  path('dashboard/chat/products/', views.search_chat_products_api, name='search_chat_products_api'),
                  # --- DASHBOARD QUẢN TRỊ ---
                  path('dashboard/', views.custom_admin_dashboard, name='custom_admin_dashboard'),
                  path('dashboard/update-order-status/<int:order_id>/', views.admin_update_order,
                       name='update_order_status'),
                  path('dashboard/mark-notifications-read/', views.mark_all_notifications_read, name='mark_notifications_read'),
                  path('dashboard/newsletter-coupons/', views.admin_newsletter_coupons, name='admin_newsletter_coupons'),
                  path('admin/', admin.site.urls),
                  path('', views.home, name='home'),
                  path('search/', views.search_product, name='search'),
                  path('san-pham/<slug:slug>/', views.product_detail, name='product_detail'),
                  path('ckeditor/', include('ckeditor_uploader.urls')),
                  path('newsletter/subscribe/', views.newsletter_subscribe, name='newsletter_subscribe'),

                  # --- TÀI KHOẢN ---
                  path('register/', views.register_user, name='register'),
                  path('login/', views.login_user, name='login'),
                  path('logout/', views.logout_user, name='logout'),
                  path('tai-khoan/', views.profile_view, name='profile'),
                  path('tai-khoan/so-dia-chi/', views.address_book, name='address_book'),
                  path('tai-khoan/so-dia-chi/sua/<int:address_id>/', views.edit_address, name='edit_address'),
                  path('tai-khoan/so-dia-chi/dat-mac-dinh/<int:address_id>/', views.set_default_address, name='set_default_address'),
                  path('tai-khoan/so-dia-chi/xoa/<int:address_id>/', views.delete_address, name='delete_address'),
                  path('api/quick-add-address/', views.quick_add_address_api, name='quick_add_address_api'),

                  # QUÊN MẬT KHẨU
                  path('password_reset/', auth_views.PasswordResetView.as_view(
                      template_name='samstore/password_reset_form.html',
                      email_template_name='samstore/password_reset_email.html',
                      subject_template_name='samstore/password_reset_subject.txt',
                  ), name='password_reset'),
                  path('password_reset/done/', auth_views.PasswordResetDoneView.as_view(
                      template_name='samstore/password_reset_done.html'
                  ), name='password_reset_done'),
                  path('reset/<uidb64>/<token>/', auth_views.PasswordResetConfirmView.as_view(
                      template_name='samstore/password_reset_confirm.html'
                  ), name='password_reset_confirm'),
                  path('reset/done/', auth_views.PasswordResetCompleteView.as_view(
                      template_name='samstore/password_reset_complete.html'
                  ), name='password_reset_complete'),

                  # --- GIỎ HÀNG & ĐƠN HÀNG ---
                  path('them-vao-gio/<int:product_id>/', views.cart_add, name='cart_add'),
                  path('gio-hang/', views.cart_detail, name='cart_detail'),
                  path('cart/remove/<int:product_id>/', views.cart_remove, name='cart_remove'),
                  path('cart/update/<int:product_id>/', views.cart_update, name='cart_update'),
                  path('checkout/', views.checkout, name='checkout'),
                  path('history/', views.order_history, name='order_history'),
                  path('order/update/<int:order_id>/', views.admin_update_order, name='admin_update_order'),
                  path('apply-coupon/', views.apply_coupon, name='apply_coupon'),
                  path('remove-coupon/', views.remove_coupon, name='remove_coupon'),
                  path('order/retry/<int:order_id>/', views.retry_payment, name='retry_payment'),

                  # --- DANH MỤC & TÍNH NĂNG ---
                  path('san-pham-moi/', views.new_products, name='new_products'),
                  path('samsung-galaxy/', views.category_samsung, name='category_samsung'),
                  path('galaxy-watch/', views.category_watch, name='category_watch'),
                  path('galaxy-tab/', views.category_tab, name='category_tab'),
                  path('galaxy-buds/', views.category_buds, name='category_buds'),
                  path('phu-kien/', views.category_accessories, name='category_accessories'),
                  path('dich-vu/', views.services, name='services'),
                  path('thu-cu-doi-moi/', views.trade_in_view, name='trade_in'),
                  path('payment/<int:order_id>/', views.payment_gate, name='payment_gate'),
                  path('payment_webhook/', views.payment_webhook, name='payment_webhook'),
                  path('payment-return/', views.payment_return, name='payment_return'),
                  path('payment/create/<int:order_id>/', views.create_payment_view, name='create_payment'),
                  path('vnpay-ipn/', views.vnpay_ipn, name='vnpay_ipn'),
                  path('momo-ipn/', views.momo_ipn, name='momo_ipn'),
                  path('payment/cancel/<int:order_id>/', views.cancel_payment, name='cancel_payment'),
                  path("payment/momo-qr/<int:order_id>/", views.momo_qr_gate, name="momo_qr_gate"),
                  path("payment/zalopay-qr/<int:order_id>/", views.zalopay_qr_gate, name="zalopay_qr_gate"),
                  path('zalopay-callback/', views.zalopay_callback, name='zalopay_callback'),
                  path('api/check-order-status/<int:order_id>/', views.check_order_status, name='check_order_status'),
                  path('dashboard/export-excel/', views.export_revenue_excel, name='export_revenue_excel'),
                  path('so-sanh/', views.comparison_view, name='comparison_view'),
                  path('so-sanh/them/<int:product_id>/', views.add_to_compare, name='add_to_compare'),
                  path('so-sanh/xoa/<int:product_id>/', views.remove_from_compare, name='remove_from_compare'),
                  path('bundle/add/<int:bundle_id>/', views.add_bundle_to_cart, name='add_bundle_to_cart'),
                  path('product/<int:product_id>/review/', views.add_product_review, name='add_product_review'),

                  # --- TIN TỨC ---
                  path('tin-tuc/', views.news_list, name='news_list'),
                  path('tin-tuc/<slug:slug>/', views.news_detail, name='news_detail'),
                  # --- THÔNG TIN & CHÍNH SÁCH ---
                  path('thong-tin/<slug:slug>/', views.info_page, name='info_page'),
              ] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)