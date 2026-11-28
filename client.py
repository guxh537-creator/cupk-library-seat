"""CUPK Information Commons client; never persists tokens or prints credentials."""
import base64
import fcntl
import json
import os
import time
from pathlib import Path

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding

BASE_URL = "https://res.cupk.edu.cn/ic-web/"


class BookingError(RuntimeError):
    pass


class TransportError(BookingError):
    pass


class Client:
    def __init__(self):
        if os.environ.get("CUPK_WEBVPN_ENABLED", "false").lower() in ("true", "1"):
            from webvpn import WebVPNSession
            self.session = WebVPNSession()
        else:
            self.session = requests.Session()
        self.session.headers.update({"lan": "1", "Accept": "application/json, text/plain, */*", "User-Agent": "CUPK-Personal-Seat-Scheduler/1.0", "Origin": "https://res.cupk.edu.cn", "Referer": "https://res.cupk.edu.cn/"})
        self.user = None

    def request(self, method, path, **kwargs):
        if method == "POST" and os.environ.get("CUPK_PROFILE"):
            # Respect the school's same-source login/POST rate limit. Both account
            # processes share this lock; requests are spaced, never retried.
            directory = Path(__file__).resolve().parent / "state"
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with open(directory / "school-post.lock", "a+") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                handle.seek(0)
                previous = float(handle.read() or "0")
                time.sleep(max(0, min(10, 10 - (time.time() - previous))))
                if path == "reserve":
                    from datetime import datetime
                    from zoneinfo import ZoneInfo
                    begin = datetime.fromisoformat(kwargs["json"]["resvBeginTime"]).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                    if datetime.now(ZoneInfo("Asia/Shanghai")) >= begin:
                        raise BookingError("等待请求间隔后开始时间已过，停止提交")
                try:
                    return self._request(method, path, **kwargs)
                finally:
                    handle.seek(0)
                    handle.truncate()
                    handle.write(str(time.time()))
                    handle.flush()
        return self._request(method, path, **kwargs)

    def _request(self, method, path, **kwargs):
        # Fixed origin, verified TLS, no redirects that could expose credentials.
        attempts = 3 if method == "GET" else 1
        for attempt in range(attempts):
            try:
                response = self.session.request(method, BASE_URL + path.lstrip("/"), timeout=(5, 10), allow_redirects=False, **kwargs)
                response.raise_for_status()
                result = response.json()
                break
            except (requests.RequestException, ValueError):
                if attempt + 1 == attempts:
                    raise TransportError(f"{method} {path}: 网络异常或响应不是 JSON") from None
                time.sleep(1)
        if not isinstance(result, dict) or "code" not in result:
            raise TransportError(f"{method} {path}: 响应格式变化")
        if result["code"] != 0:
            message = str(result.get("message", "请求失败"))[:300]
            raise BookingError(f"{path}: {message} (code={result['code']})")
        return result

    def config(self):
        rows = self.request("GET", "sysConfig/public")["data"]
        return {r["sysKey"]: r["sysValue"] for r in rows}

    def login(self, credentials_path):
        username, password = os.environ.get("CUPK_USERNAME"), os.environ.get("CUPK_PASSWORD")
        if not (username and password):
            path = Path(credentials_path)
            if path.stat().st_mode & 0o077:
                raise BookingError("账号文件权限过宽，请执行 chmod 600 后重试")
            credentials = json.loads(path.read_text())
            username, password = credentials["username"], credentials["password"]
        config = self.config()
        if int(config.get("loginCode") or 0) & 1:
            raise BookingError("网站开启了登录验证码，需要人工处理")
        key = self.request("GET", "login/publicKey")["data"]
        pem = key["publicKey"]
        if "BEGIN" not in pem:
            pem = "-----BEGIN PUBLIC KEY-----\n" + pem + "\n-----END PUBLIC KEY-----"
        public_key = serialization.load_pem_public_key(pem.encode())
        encrypted = base64.b64encode(public_key.encrypt((password + ";" + key["nonceStr"]).encode(), padding.PKCS1v15())).decode()
        self.user = self.request("POST", "login/user", json={"logonName": username, "password": encrypted, "captcha": "", "privacy": True, "consoleType": 16})["data"]
        if str(self.user.get("logonName")) != username:
            raise BookingError("登录身份与配置账号不一致")
        self.session.headers["token"] = self.user["token"]
        return self.config()

    def seats(self, day, room_id):
        data = self.request("GET", "reserve", params={"roomIds": room_id, "resvDates": day.strftime("%Y%m%d"), "sysKind": 8})["data"]
        if not isinstance(data, list):
            raise BookingError("座位列表格式变化")
        return data

    def own_reservations(self, day):
        params = {"page": 1, "pageNum": 100, "sysKind": 8, "beginDate": day.isoformat(), "endDate": day.isoformat(), "orderKey": "resv_begin_time", "orderModel": "desc"}
        result = self.request("GET", "reserve/resvInfo", params=params)
        if not isinstance(result["data"], list) or (result.get("count") or 0) > 100:
            raise BookingError("个人预约列表格式变化或数量过多，停止提交")
        return result["data"]

    def tips(self, seat, begin):
        return self.request("GET", "device/tips", params={"devId": seat["devId"], "classKind": 8, "resvRuleId": seat["resvRule"]["ruleId"], "chooseBeginTime": begin, "isConsole": "false"})

    def submit(self, seat, begin, end):
        acc_no = self.user["accNo"]
        return self.request("POST", "reserve", json={"sysKind": 8, "appAccNo": acc_no, "memberKind": 1, "resvMember": [acc_no], "resvBeginTime": begin, "resvEndTime": end, "testName": "", "captcha": "", "resvProperty": 0, "resvDev": [seat["devId"]], "memo": ""})
