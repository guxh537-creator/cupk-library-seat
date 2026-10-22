"""Durable per-day claims in the private repository, before any booking POST."""
import base64
import fcntl
import json
import os
import re

import requests
from client import BookingError
from reserve import ROOT, profile_name


class GitHubJournal:
    def __init__(self, day):
        repository = os.environ.get("GITHUB_REPOSITORY", "")
        token = os.environ.get("GH_STATE_TOKEN", "")
        self.branch = os.environ.get("GITHUB_REF_NAME", "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or not token or not self.branch:
            raise BookingError("缺少 GitHub 仓库、分支或状态写入令牌")
        self.base = f"https://api.github.com/repos/{repository}"
        profile = profile_name()
        prefix = "" if profile == "primary" else f"{profile}/"
        self.url = f"{self.base}/contents/booking-state/{prefix}{day.isoformat()}.json"
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        self.sha = None
        self.loaded = False
        metadata = self.request("GET", self.base, expected=(200,)).json()
        if metadata.get("private") is not True or metadata.get("default_branch") != self.branch:
            raise BookingError("只能在私有仓库的默认分支运行")

    def request(self, method, url, expected, **kwargs):
        try:
            response = self.session.request(method, url, timeout=(5, 10), allow_redirects=False, **kwargs)
        except requests.RequestException:
            raise BookingError("GitHub 状态请求异常，停止提交以防重复预约") from None
        if response.status_code not in expected:
            raise BookingError(f"GitHub 状态请求失败 HTTP {response.status_code}，停止提交")
        return response

    def read(self):
        response = self.request("GET", self.url, (200, 404), params={"ref": self.branch})
        self.loaded = True
        if response.status_code == 404:
            self.sha = None
            return None
        data = response.json()
        self.sha = data["sha"]
        return json.loads(base64.b64decode(data["content"]))

    def save(self, value):
        if not self.loaded:
            raise BookingError("必须先读取 GitHub 当天执行记录")
        # If another process creates/changes the record, GitHub rejects this stale SHA.
        # A timeout is never retried: we may already have created the durable claim.
        payload = {"message": "Record daily library reservation status", "branch": self.branch,
                   "content": base64.b64encode(json.dumps(value, ensure_ascii=False).encode()).decode()}
        if self.sha:
            payload["sha"] = self.sha
        # GitHub Contents API commits to the same branch can conflict even for
        # different files. Serialize the two local workers' short write requests.
        directory = ROOT / "state"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(directory / "github-write.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            response = self.request("PUT", self.url, (200, 201), json=payload)
        self.sha = response.json()["content"]["sha"]
