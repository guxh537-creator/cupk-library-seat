import json
import os
import subprocess
import sys

from client import BookingError
from reserve import ROOT, log, profile_name


def account_env(profile, source):
    if profile == "primary":
        suffix = ""
    elif profile == "secondary":
        suffix = "_2"
    elif profile == "tertiary":
        suffix = "_3"
    elif profile == "quaternary":
        suffix = "_4"
    else:
        raise BookingError("未知的预约账号配置")
    username, password = source.get("CUPK_USERNAME" + suffix), source.get("CUPK_PASSWORD" + suffix)
    if not (username and password):
        if profile == "secondary":
            account_file = ".secrets/account-secondary.json"
        elif profile == "tertiary":
            account_file = ".secrets/account-tertiary.json"
        elif profile == "quaternary":
            account_file = ".secrets/account-quaternary.json"
        else:
            account_file = ".secrets/account.json"
        path = ROOT / account_file
        if path.exists():
            if path.stat().st_mode & 0o077:
                raise BookingError("账号文件权限必须为 600")
            creds = json.loads(path.read_text())
            username, password = creds.get("username"), creds.get("password")
    if not username or not password:
        raise BookingError(f"{profile} 缺少 GitHub Secrets 或本地账号凭证")
    env = {k: v for k, v in source.items()
           if k not in ("CUPK_USERNAME", "CUPK_PASSWORD",
                        "CUPK_USERNAME_2", "CUPK_PASSWORD_2",
                        "CUPK_USERNAME_3", "CUPK_PASSWORD_3",
                        "CUPK_USERNAME_4", "CUPK_PASSWORD_4")}
    env.update(CUPK_PROFILE=profile, CUPK_USERNAME=username, CUPK_PASSWORD=password)
    return env


def run_account(profile, mode):
    try:
        env = account_env(profile, os.environ)
        result = subprocess.run([sys.executable, "-u", str(ROOT / "multi_account.py"), "--worker", mode],
                                cwd=ROOT, env=env, check=False)
        log(f"{profile} {mode} {'成功' if result.returncode == 0 else '失败'}")
        return result.returncode == 0
    except (BookingError, OSError) as exc:
        log(f"{profile} 失败：{exc}")
        return False


def run_all(mode):
    profiles = ["primary"]
    if mode == "check" or os.environ.get("CUPK_SECONDARY_ENABLED", "true").lower() in ("true", "1"):
        profiles.append("secondary")
    if mode == "check" or os.environ.get("CUPK_TERTIARY_ENABLED", "false").lower() in ("true", "1"):
        profiles.append("tertiary")
    if mode == "check" or os.environ.get("CUPK_QUATERNARY_ENABLED", "false").lower() in ("true", "1"):
        profiles.append("quaternary")
    # Finish the primary attempt before starting subsequent accounts. Each account
    # has its own process, credentials, session and daily reservation journal.
    results = []
    for profile in profiles:
        log(f"开始 {profile} {mode}（主账号优先，依次执行）")
        results.append(run_account(profile, mode))
    if not all(results):
        raise BookingError("至少一个账号运行失败，请查看对应座位的日志")


def main():
    if sys.argv[1:] in (["check"], ["run"]):
        run_all(sys.argv[1])
    elif sys.argv[1:] == ["--worker", "run"]:
        result = subprocess.run([sys.executable, "-u", str(ROOT / "qr_reserve.py"), "run"], check=False)
        if result.returncode != 0:
            raise BookingError(f"{profile_name()} 扫码预约运行失败")
    elif sys.argv[1:] == ["--worker", "check"]:
        result = subprocess.run([sys.executable, "-u", str(ROOT / "qr_reserve.py"), "check"], check=False)
        if result.returncode != 0:
            raise BookingError(f"{profile_name()} 扫码只读检查失败")
    else:
        raise BookingError("用法：python multi_account.py check|run")


if __name__ == "__main__":
    try:
        main()
    except (BookingError, OSError, ValueError, KeyError, TypeError) as exc:
        log(f"失败：{exc}")
        sys.exit(1)
