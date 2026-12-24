import hashlib
import hmac
import urllib.parse


class VNPay:

    def __init__(self):
        self.requestData = {}

    def get_payment_url(self, payment_url, secret_key):
        # Sắp xếp các tham số theo bảng chữ cái
        sorted_data = sorted(self.requestData.items())

        # Tạo chuỗi query string
        query_string = ''
        has_ref = False
        for k, v in sorted_data:
            if has_ref:
                query_string += '&' + k + '=' + urllib.parse.quote_plus(str(v))
            else:
                query_string += k + '=' + urllib.parse.quote_plus(str(v))
                has_ref = True

        # Băm HMAC-SHA512 chuẩn VNPay v2.1.0
        hash_value = hmac.new(
            secret_key.encode('utf-8'),
            query_string.encode('utf-8'),
            hashlib.sha512,
        ).hexdigest()

        return f'{payment_url}?{query_string}&vnp_SecureHash={hash_value}'

    def validate_response(self, input_data, secret_key):
        """Kiểm tra chữ ký bảo mật trả về từ VNPAY"""
        vnp_SecureHash = input_data.get('vnp_SecureHash', '')

        # Lọc bỏ các tham số hash không đưa vào chuỗi kiểm tra
        data = {}
        for key, value in input_data.items():
            if key not in ['vnp_SecureHash', 'vnp_SecureHashType']:
                data[key] = value

        sorted_data = sorted(data.items())
        query_string = ''
        has_ref = False
        for k, v in sorted_data:
            if str(v):
                if has_ref:
                    query_string += '&' + k + '=' + urllib.parse.quote_plus(str(v))
                else:
                    query_string += k + '=' + urllib.parse.quote_plus(str(v))
                    has_ref = True

        hash_value = hmac.new(
            secret_key.encode('utf-8'),
            query_string.encode('utf-8'),
            hashlib.sha512,
        ).hexdigest()

        return hash_value == vnp_SecureHash