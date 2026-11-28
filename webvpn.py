"""School WebVPN transport for the existing library API client."""
import json
import os
from pathlib import Path
from urllib.parse import urljoin

import requests

from client import BASE_URL, BookingError


LOGIN_URL = "https://webvpn.cupk.edu.cn:8569/security/login"
GATEWAY_URL = "https://webvpn.cupk.edu.cn:8567/webvpn/"
PROXY_PREFIX = GATEWAY_URL + "http/-----"
ROOT = Path(__file__).resolve().parent


class WebVPNSession(requests.Session):
    def __init__(self):
        super().__init__()
        self._authenticated = False

    def _login(self):
        username = os.environ.get("CUPK_WEBVPN_USERNAME")
        password = os.environ.get("CUPK_WEBVPN_PASSWORD")
        if not username and not password:
            path = ROOT / ".secrets/webvpn.json"
            if not path.exists():
                raise BookingError("缺少学校 WebVPN 账号和密码")
            if path.stat().st_mode & 0o077:
                raise BookingError("WebVPN 账号文件权限必须为 600")
            credentials = json.loads(path.read_text())
            username, password = credentials.get("username"), credentials.get("password")
        if not username or not password:
            raise BookingError("学校 WebVPN 账号和密码必须同时提供")

        try:
            response = super().request(
                "POST", LOGIN_URL,
                data={"username": username, "password": password,
                      "return_to": GATEWAY_URL, "target": ""},
                headers={"Accept": "text/html,application/xhtml+xml",
                         "Origin": "https://webvpn.cupk.edu.cn:8569",
                         "Referer": LOGIN_URL, "token": None},
                timeout=(5, 10), allow_redirects=False)
        except requests.RequestException:
            raise BookingError("学校 WebVPN 连接失败，未进入预约流程") from None

        destination = urljoin(LOGIN_URL, response.headers.get("Location", ""))
        if response.status_code != 302 or destination != GATEWAY_URL:
            raise BookingError("学校 WebVPN 登录未通过，请核对融合门户账号和密码")
        self.cookies.update(response.cookies)
        if not self.cookies.get("vpn_sso_token"):
            raise BookingError("学校 WebVPN 登录响应缺少认证会话")
        self._authenticated = True

    def request(self, method, url, **kwargs):
        if not url.startswith(BASE_URL):
            raise BookingError("WebVPN 传输仅支持学校图书馆接口")
        if not self._authenticated:
            self._login()
        kwargs["allow_redirects"] = False
        return super().request(method, PROXY_PREFIX + url, **kwargs)
