#!/usr/bin/env python3
"""GitHub Actions entry point: early startup, read-only manual runs, persistent claims."""
from datetime import timedelta
import os
import sys
import time

from client import Client, BookingError
from github_state import GitHubJournal
from reserve import ROOT, at, execute, guard_config, load_config, lock, log, now, planned_times, profile_name


def wait_for_prepare(c, clock=now, sleeper=time.sleep):
    current = clock()
    target = at(current.date(), c["submit_at"])
    if not target - timedelta(minutes=30) <= current < at(current.date(), c["latest_start_at"]):
        raise BookingError(f"任务启动过早或已无法在 {c['latest_start_at']} 前开始预约，停止提交")
    prepare = target - timedelta(seconds=30)
    while clock() < prepare:
        sleeper(max(0, min(30, (prepare-clock()).total_seconds())))
    return target


def main():
    if os.environ.get("GITHUB_EVENT_NAME") != "schedule" or os.environ.get("GITHUB_RUN_ATTEMPT") != "1":
        raise BookingError("真实预约只允许首次定时运行；手动运行和重新运行只做检查")
    if os.environ.get("CUPK_ENABLED") != "true" or os.environ.get("CUPK_FREE_ONLY") != "true":
        raise BookingError("尚未确认零付费限制并启用自动预约")
    c = load_config()
    secondary = profile_name() == "secondary"
    if secondary and os.environ.get("CUPK_SECONDARY_ENABLED") != "true":
        raise BookingError("第二个账号尚未启用")
    state_dir = ROOT / "state" / "secondary" if secondary else ROOT / "state"
    target = wait_for_prepare(c)
    journal = GitHubJournal(target.date())
    client = Client()
    config = client.login(ROOT / (".secrets/account-secondary.json" if secondary else ".secrets/account.json"))
    guard_config(config)
    while now() < target:
        time.sleep(max(0, min(1, (target-now()).total_seconds())))
    if now().date() != target.date():
        raise BookingError("准备期间日期变化，停止提交")
    planned_times(c, now())
    with lock(state_dir):
        execute(client, c, state_dir, journal=journal)


if __name__ == "__main__":
    try:
        main()
    except (BookingError, OSError, ValueError, KeyError, TypeError) as exc:
        log(f"失败：{exc}")
        sys.exit(1)
