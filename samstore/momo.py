import hashlib
import hmac
import json
import time
import requests


class MoMoPay:
    def __init__(self, partner_code, access_key, secret_key, endpoint):
        self.partner_code = str(partner_code).strip()
        self.access_key = str(access_key).strip()
        self.secret_key = str(secret_key).strip()
        self.endpoint = endpoint

    def create_payment(self, order_id, amount, order_info, redirect_url, ipn_url):
        unique_id = f"{order_id}_{int(time.time())}"
        amount_int = int(amount)
        amount_str = str(amount_int)
        extra_data = ''
        request_type = 'captureWallet'
        safe_order_info = str(order_info).strip()

        raw_signature = (
            f'accessKey={self.access_key}'
            f'&amount={amount_str}'
            f'&extraData={extra_data}'
            f'&ipnUrl={ipn_url}'
            f'&orderId={unique_id}'
            f'&orderInfo={safe_order_info}'
            f'&partnerCode={self.partner_code}'
            f'&redirectUrl={redirect_url}'
            f'&requestId={unique_id}'
            f'&requestType={request_type}'
        )
        signature = hmac.new(
            self.secret_key.encode('utf-8'),
            raw_signature.encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()

        payload = {
            'partnerCode': self.partner_code,
            'partnerName': 'SamStore',
            'storeId': 'SamStore',
            'requestId': unique_id,
            'amount': amount_int,
            'orderId': unique_id,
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
        try:
            response = requests.post(
                self.endpoint, data=json.dumps(payload), headers=headers, timeout=15
            )
            return response.json()
        except requests.exceptions.RequestException as e:
            print(f'Lỗi kết nối MoMo Gateway: {e}')
            return {'resultCode': 99, 'message': str(e)}

    def verify_ipn_signature(self, data: dict) -> bool:
        received_sig = str(data.get('signature', ''))
        if not received_sig or not self.secret_key:
            return False

        raw_signature = (
            f"accessKey={self.access_key}"
            f"&amount={data.get('amount', '')}"
            f"&extraData={data.get('extraData', '')}"
            f"&message={data.get('message', '')}"
            f"&orderId={data.get('orderId', '')}"
            f"&orderInfo={data.get('orderInfo', '')}"
            f"&orderType={data.get('orderType', '')}"
            f"&partnerCode={data.get('partnerCode', '')}"
            f"&payType={data.get('payType', '')}"
            f"&requestId={data.get('requestId', '')}"
            f"&responseTime={data.get('responseTime', '')}"
            f"&resultCode={data.get('resultCode', '')}"
            f"&transId={data.get('transId', '')}"
        )
        expected_sig = hmac.new(
            self.secret_key.encode('utf-8'),
            raw_signature.encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(received_sig, expected_sig)