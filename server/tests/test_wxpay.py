"""微信支付 v3 协议层测试：签名串、金额换算、回调验签与解密。

不联网、不需要真实商户号：现场生成一对 RSA 密钥当「商户私钥/支付公钥」，
把协议细节钉死。这些地方一旦写错，线上表现是「参数错误」或「验签失败」，
排查成本极高，必须由单测守住。
"""
from __future__ import annotations

import base64
import json
import tempfile
import time
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import settings
from app.services import wxpay

PATCHED = (
    "WXPAY_MCHID", "WXPAY_CERT_SERIAL", "WXPAY_PRIVATE_KEY_PATH",
    "WXPAY_PUBLIC_KEY_PATH", "WXPAY_API_V3_KEY", "WX_APPID",
)


class WxPayProtocolTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved = {k: getattr(settings, k) for k in PATCHED}
        cls._tmp = tempfile.TemporaryDirectory()

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.private_key = key
        cls.public_key = key.public_key()

        priv_path = Path(cls._tmp.name) / "apiclient_key.pem"
        priv_path.write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        pub_path = Path(cls._tmp.name) / "pub_key.pem"
        pub_path.write_bytes(
            cls.public_key.public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )

        settings.WXPAY_MCHID = "1900000001"
        settings.WXPAY_CERT_SERIAL = "TESTSERIAL0001"
        settings.WXPAY_PRIVATE_KEY_PATH = str(priv_path)
        settings.WXPAY_PUBLIC_KEY_PATH = str(pub_path)
        settings.WXPAY_API_V3_KEY = "0123456789abcdef0123456789abcdef"
        settings.WX_APPID = "wxtestappid"

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        for k, v in cls._saved.items():
            setattr(settings, k, v)

    # ---------- 金额 ----------
    def test_yuan_to_fen_avoids_float_error(self):
        # 0.1+0.2=0.30000000000000004：int(*100) 会得到 30，但 1.15*100 会得到 114
        self.assertEqual(wxpay.yuan_to_fen(0.1 + 0.2), 30)
        self.assertEqual(wxpay.yuan_to_fen(1.15), 115)
        self.assertEqual(wxpay.yuan_to_fen(19.99), 1999)
        self.assertEqual(wxpay.yuan_to_fen("2590"[:2] + ".90"), 2590)

    def test_yuan_to_fen_dirty_is_zero(self):
        for bad in (None, "", "abc", -1, 0):
            self.assertEqual(wxpay.yuan_to_fen(bad), 0, msg=repr(bad))

    # ---------- 请求签名 ----------
    def test_authorization_signature_verifies(self):
        body = '{"a":1}'
        header = wxpay.build_authorization("POST", "/v3/pay/transactions/jsapi", body)
        self.assertTrue(header.startswith("WECHATPAY2-SHA256-RSA2048 "))

        fields = {}
        for part in header[len("WECHATPAY2-SHA256-RSA2048 "):].split(","):
            k, v = part.split("=", 1)
            fields[k.strip()] = v.strip('"')

        message = (
            f"POST\n/v3/pay/transactions/jsapi\n{fields['timestamp']}\n{fields['nonce_str']}\n{body}\n"
        )
        # 验签通过 = 待签名串构造完全正确
        self.public_key.verify(
            base64.b64decode(fields["signature"]),
            message.encode(),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        self.assertEqual(fields["mchid"], "1900000001")
        self.assertEqual(fields["serial_no"], "TESTSERIAL0001")

    def test_jsapi_pay_params_signature(self):
        params = wxpay.build_jsapi_pay_params("wx_prepay_123", "wxtestappid")
        message = (
            f"wxtestappid\n{params['timeStamp']}\n{params['nonceStr']}\n{params['package']}\n"
        )
        self.public_key.verify(
            base64.b64decode(params["paySign"]),
            message.encode(),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        self.assertEqual(params["package"], "prepay_id=wx_prepay_123")
        self.assertEqual(params["signType"], "RSA")

    # ---------- 回调解密 ----------
    def _encrypt(self, payload: dict) -> dict:
        nonce = "abcdefghijkl"
        aad = "transaction"
        cipher = AESGCM(settings.WXPAY_API_V3_KEY.encode())
        ct = cipher.encrypt(nonce.encode(), json.dumps(payload).encode(), aad.encode())
        return {
            "nonce": nonce,
            "associated_data": aad,
            "ciphertext": base64.b64encode(ct).decode(),
        }

    def test_decrypt_resource_roundtrip(self):
        plain = {"out_trade_no": "o-abc", "trade_state": "SUCCESS"}
        self.assertEqual(wxpay.decrypt_resource(self._encrypt(plain)), plain)

    def test_decrypt_with_wrong_key_raises(self):
        resource = self._encrypt({"x": 1})
        saved = settings.WXPAY_API_V3_KEY
        settings.WXPAY_API_V3_KEY = "ffffffffffffffffffffffffffffffff"
        try:
            with self.assertRaises(wxpay.WxPayError):
                wxpay.decrypt_resource(resource)
        finally:
            settings.WXPAY_API_V3_KEY = saved

    # ---------- 回调验签 ----------
    def _build_notify(self, plain: dict, *, tamper: bool = False, ts: int | None = None):
        body = json.dumps(
            {"id": "evt-1", "event_type": "TRANSACTION.SUCCESS", "resource": self._encrypt(plain)}
        ).encode()
        timestamp = str(ts if ts is not None else int(time.time()))
        nonce = "nonce123456"
        message = f"{timestamp}\n{nonce}\n".encode() + body + b"\n"
        signature = base64.b64encode(
            self.private_key.sign(message, padding.PKCS1v15(), hashes.SHA256())
        ).decode()
        headers = {
            "Wechatpay-Timestamp": timestamp,
            "Wechatpay-Nonce": nonce,
            "Wechatpay-Signature": "AAAA" if tamper else signature,
            "Wechatpay-Serial": "PUB_KEY_ID_1",
        }
        return headers, body

    def test_verify_notify_ok(self):
        headers, body = self._build_notify({"out_trade_no": "o-abc", "trade_state": "SUCCESS"})
        plain = wxpay.verify_notify(headers, body)
        self.assertEqual(plain["out_trade_no"], "o-abc")
        self.assertEqual(plain["_event_type"], "TRANSACTION.SUCCESS")

    def test_verify_notify_rejects_tampered_signature(self):
        headers, body = self._build_notify({"x": 1}, tamper=True)
        with self.assertRaises(wxpay.WxPayError) as ctx:
            wxpay.verify_notify(headers, body)
        self.assertIn("验签失败", str(ctx.exception))

    def test_verify_notify_rejects_replay(self):
        headers, body = self._build_notify({"x": 1}, ts=int(time.time()) - 3600)
        with self.assertRaises(wxpay.WxPayError) as ctx:
            wxpay.verify_notify(headers, body)
        self.assertIn("容差", str(ctx.exception))

    def test_verify_notify_requires_headers(self):
        with self.assertRaises(wxpay.WxPayError):
            wxpay.verify_notify({}, b"{}")


if __name__ == "__main__":
    unittest.main()
