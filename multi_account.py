"""Two isolated booking processes share one GitHub runner and its waiting time."""
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import sys

from client import BookingError
from reserve import ROOT, log, now


def account_env(profile, source):
    suffix = "" if profile == "primary" else "_2"
    username, password = source.get("CUPK_USERNAME" + suffix), source.get("CUPK_PASSWORD" + suffix)
    if not username or not password:
        raise BookingError(f"{profile} 缺少 GitHub Secrets")
    env = {k: v for k, v in source.items()
           if k not in ("CUPK_USERNAME", "CUPK_PASSWORD", "CUPK_USERNAME_2", "CUPK_PASSWORD_2")}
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
    if mode == "check" or os.environ.get("CUPK_SECONDARY_ENABLED") == "true":
        profiles.append("secondary")
    # Separate processes isolate credentials and school sessions. A failure in one
    # never cancels the other; both sleep on the same runner, so minutes aren't doubled.
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda profile: run_account(profile, mode), profiles))
    if not all(results):
        raise BookingError("至少一个账号运行失败，请查看对应座位的日志")


def main():
    if sys.argv[1:] in (["check"], ["run"]):
        run_all(sys.argv[1])
    elif sys.argv[1:] == ["--worker", "run"]:
        from cloud_run import main as book
        book()
    elif sys.argv[1:] == ["--worker", "check"]:
        result = subprocess.run([sys.executable, "-u", str(ROOT / "reserve.py"), "check"], check=False)
        if result.returncode:
            raise BookingError("学校系统只读检查失败")
        from github_state import GitHubJournal
        GitHubJournal(now().date()).read()
        log(f"{os.environ['CUPK_PROFILE']} Private repository state access OK")
    else:
        raise BookingError("用法：python multi_account.py check|run")


if __name__ == "__main__":
    try:
        main()
    except (BookingError, OSError, ValueError, KeyError, TypeError) as exc:
        log(f"失败：{exc}")
        sys.exit(1)
