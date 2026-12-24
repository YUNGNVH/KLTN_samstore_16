import hashlib
import hmac
import json
import requests


class MoMoPay:

    def __init__(self, partner_code, access_key, secret_key, endpoint):
        self.partner_code = str(partner_code).strip()
        self.access_key = str(access_key).strip()
        self.secret_key = str(secret_key).strip()
        self.endpoint = endpoint

    def create_payment(
            self, order_id, amount, order_info, redirect_url, ipn_url
    ):
        request_id = str(order_id)
        order_id_str = str(order_id)
        amount_str = str(int(amount))
        extra_data = ''
        request_type = 'captureWallet'
        safe_order_info = str(order_info).strip()

        # Chuỗi rawSignature xếp theo thứ tự Alphabet bắt buộc của MoMo v2
        raw_signature = (
            f'accessKey={self.access_key}'
            f'&amount={amount_str}'
            f'&extraData={extra_data}'
            f'&ipnUrl={ipn_url}'
            f'&orderId={order_id_str}'
            f'&orderInfo={safe_order_info}'
            f'&partnerCode={self.partner_code}'
            f'&redirectUrl={redirect_url}'
            f'&requestId={request_id}'
            f'&requestType={request_type}'
        )

        # Băm HMAC-SHA256
        signature = hmac.new(
            self.secret_key.encode('utf-8'),
            raw_signature.encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()

        # Payload JSON gửi sang MoMo
        payload = {
            'partnerCode': self.partner_code,
            'partnerName': 'SamStore',
            'storeId': 'SamStore',
            'requestId': request_id,
            'amount': int(amount),
            'orderId': order_id_str,
            'orderInfo': safe_order_info,
            'redirectUrl': redirect_url,
            'ipnUrl': ipn_url,
            'lang': 'vi',
            'requestType': request_type,
            'autoCapture': True,
            'extraData': extra_data,
            'signature': signature,
        }

        headers = {'Content-Type': 'application/json; charset=UTF-8'}

        # 🔥 BỔ SUNG: Thêm timeout=15 và try-except bắt lỗi kết nối khi khởi động
        try:
            response = requests.post(
                self.endpoint, data=json.dumps(payload), headers=headers, timeout=15
            )
            return response.json()
        except requests.exceptions.RequestException as e:
            print(f'Lỗi kết nối MoMo Gateway: {e}')
            return {'resultCode': 99, 'message': str(e)}