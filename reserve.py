#!/usr/bin/env python3
"""Daily same-day booking. Check is read-only; run requires the explicit --submit flag."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta
import fcntl
import getpass
import json
import os
from pathlib import Path
import sys
import time
from zoneinfo import ZoneInfo

from client import Client, BookingError, TransportError

ROOT = Path(__file__).resolve().parent
TZ = ZoneInfo("Asia/Shanghai")
FORMAT = "%Y-%m-%d %H:%M:%S"


def now():
    return datetime.now(TZ)


def log(message):
    print(f"{now().isoformat(timespec='seconds')} {message}", flush=True)


def at(day, clock):
    return datetime.fromisoformat(f"{day.isoformat()}T{clock}:00").replace(tzinfo=TZ)


def parse_time(value):
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, TZ)
    parsed = datetime.fromisoformat(str(value).replace("/", "-"))
    return parsed.replace(tzinfo=TZ) if parsed.tzinfo is None else parsed.astimezone(TZ)


def profile_name():
    profile = os.environ.get("CUPK_PROFILE", "primary")
    if profile not in ("primary", "secondary", "tertiary", "quaternary"):
        raise BookingError("未知的预约账号配置")
    return profile


def load_config():
    p = profile_name()
    if p == "primary":
        filename = "config.json"
    elif p == "secondary":
        filename = "config-secondary.json"
    elif p == "tertiary":
        filename = "config-tertiary.json"
    else:
        filename = "config-quaternary.json"
    c = json.loads((ROOT / filename).read_text())
    if c["timezone"] != "Asia/Shanghai":
        raise BookingError("本项目固定使用北京时间")
    day = now().date()
    start, end = at(day, c["start_at"]), at(day, c["end_at"])
    if not start <= at(day, c["latest_start_at"]) < end:
        raise BookingError("开始、最晚开始和结束时间配置有误")
    return c


def planned_times(c, current):
    day = current.date()
    begin, end = at(day, c["start_at"]), at(day, c["end_at"])
    if current < at(day, c["submit_at"]):
        raise BookingError("尚未到提交时间")
    if current >= begin and c["allow_next_minute"]:
        # Same adjustment as the website's form when the nominal start has passed.
        begin = (current + timedelta(minutes=1)).replace(second=0, microsecond=0)
    elif current > begin:
        raise BookingError("严格开始时间已过，停止预约")
    if begin > at(day, c["latest_start_at"]) or begin >= end:
        raise BookingError("已超过允许的最晚开始时间，今天不补约")
    return begin, end


def select_seat(seats, c):
    found = [s for s in seats if s.get("devName") == c["seat_name"]]
    if len(found) != 1:
        raise BookingError("未唯一找到目标座位")
    seat = found[0]
    if seat.get("devId") != c["seat_id"] or seat.get("roomId") != c["room_id"]:
        raise BookingError("座位或区域编号变化，停止预约")
    return seat


def validate_seat(seat, begin, end):
    if seat.get("onlyView") or not (int(seat.get("devProp") or 0) & 2):
        raise BookingError("目标座位不允许网站预约")
    rule = seat.get("resvRule") or {}
    if not rule or not seat.get("openTimes"):
        raise BookingError("今天不开放或无预约规则")
    minutes = (end - begin).total_seconds() / 60
    if not float(rule["minResvTime"]) <= minutes <= float(rule["maxResvTime"]):
        raise BookingError("预约时长不符合当前规则")
    if not any(at(begin.date(), r["openStartTime"]) <= begin < end <= at(begin.date(), r["openEndTime"]) for r in seat["openTimes"]):
        raise BookingError("预约时段不在开放时间内")
    for reservation in seat.get("resvInfo", []):
        if int(reservation.get("resvStatus") or 0) & 128:
            continue
        if parse_time(reservation["startTime"]) < end and parse_time(reservation["endTime"]) > begin:
            raise BookingError(f"{seat.get('devName', '目标座位')} 在目标时段已被占用，未选择其他座位")


def active(record):
    status = int(record.get("resvStatus") or 0)
    # Same statuses as the website's personal reservations (pending/active/approval/away).
    return not status & (16 | 128 | 512) and bool(status & (2 | 4 | 256 | 1024 | 2048 | 8192))


def matches(record, c, begin, end):
    devices = record.get("resvDevInfoList") or []
    correct_seat = any(str(d.get("devId")) == str(c["seat_id"]) for d in devices)
    return active(record) and correct_seat and parse_time(record["resvBeginTime"]) == begin and parse_time(record["resvEndTime"]) == end


def matching_existing(records, c, day):
    for record in records:
        if not active(record):
            continue
        begin = parse_time(record["resvBeginTime"])
        end = at(day, c["end_at"])
        if at(day, c["start_at"]) <= begin <= at(day, c["latest_start_at"]) and matches(record, c, begin, end):
            return record
    return None


def guard_config(config):
    if str(config.get("resvCode") or "0") != "0":
        raise BookingError("网站开启了预约验证码，需要人工处理")
    if str(config.get("needToKnow") or ""):
        raise BookingError("预约须知配置已变化，请先在网站查看后更新程序")
    if int(config.get("resvthememust") or 0) & 8 or int(config.get("classKindMemoRequired") or 0) & 8:
        raise BookingError("网站新增了必填项，需要更新程序")


def save_state(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    with open(temporary, "w", encoding="utf-8") as f:
        os.chmod(temporary, 0o600)
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    temporary.replace(path)


@contextmanager
def lock(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(directory / "booking.lock", "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BookingError("另一个预约进程正在运行") from None
        yield


class LocalJournal:
    def __init__(self, state_dir, day):
        self.path = state_dir / f"{day.isoformat()}.json"

    def read(self):
        return json.loads(self.path.read_text()) if self.path.exists() else None

    def save(self, value):
        save_state(self.path, value)


def execute(client, c, state_dir, clock=now, sleeper=time.sleep, journal=None):
    day = clock().date()
    journal = journal or LocalJournal(state_dir, day)
    records = client.own_reservations(day)
    existing = matching_existing(records, c, day)
    if existing:
        journal.read()
        journal.save({"status": "confirmed", "reservation_id": existing["resvId"]})
        log("已有符合要求的预约，跳过提交")
        return
    previous = journal.read()
    if previous is not None:
        raise BookingError(f"今日已有执行记录（{previous.get('status')}），先人工核对网站；不重复提交")
    if any(active(r) for r in records):
        raise BookingError("今天已有其他有效预约，请先人工核对；程序不取消原预约")
    seat = select_seat(client.seats(day, c["room_id"]), c)
    begin, end = planned_times(c, clock())
    validate_seat(seat, begin, end)
    client.tips(seat, begin.strftime(FORMAT))
    # Network checks can cross a minute boundary; rebuild times just before POST.
    if clock().date() != day:
        raise BookingError("检查期间日期变化，停止提交")
    begin, end = planned_times(c, clock())
    validate_seat(seat, begin, end)
    state = {"status": "submitting", "seat": c["seat_name"], "begin": begin.strftime(FORMAT), "end": end.strftime(FORMAT)}
    journal.save(state)
    log(f"提交 {c['seat_name']} {state['begin']} 至 {state['end']}")
    try:
        client.submit(seat, state["begin"], state["end"])
    except TransportError:
        state["status"] = "unknown"
        journal.save(state)
        log("提交响应不明，查询个人预约确认；不重复发送 POST")
    except BookingError:
        state["status"] = "rejected"
        journal.save(state)
        raise
    # A successful POST alone is not enough: verify the exact seat and timestamps.
    for attempt in range(3):
        if attempt:
            sleeper(2)
        try:
            records = client.own_reservations(day)
            found = next((r for r in records if matches(r, c, begin, end)), None)
        except BookingError:
            continue
        if found:
            state.update(status="confirmed", reservation_id=found["resvId"])
            journal.save(state)
            log(f"已确认预约成功：{c['seat_name']} {begin.strftime('%H:%M')}–{end.strftime('%H:%M')}")
            return
    state["status"] = "unknown"
    journal.save(state)
    raise BookingError("无法确认提交结果，请查看个人中心；已保留记录以防重复预约")


def setup_credentials(path):
    username = input("学工号：").strip()
    password = getpass.getpass("图书馆预约密码（不显示）：")
    if not username or not password:
        raise BookingError("账号密码不能为空")
    save_state(path, {"username": username, "password": password})
    log("账号已保存到权限为 600 的本地私密文件")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check", "run", "setup"])
    parser.add_argument("--submit", action="store_true", help="真实提交；仅 run 可用")
    parser.add_argument("--credentials", type=Path, default=ROOT / ".secrets/account.json")
    parser.add_argument("--state-dir", type=Path, default=ROOT / "state")
    args = parser.parse_args()
    if args.command == "setup":
        setup_credentials(args.credentials)
        return
    c = load_config()
    if args.command == "run" and not args.submit:
        raise BookingError("run 需要 --submit；只读检查请使用 check")
    if args.command == "check":
        client = Client()
        config = client.login(args.credentials)
        guard_config(config)
        day = now().date()
        seat = select_seat(client.seats(day, c["room_id"]), c)
        rule = seat.get("resvRule") or {}
        # Verify duration/opening policy without treating today's occupancy as a setup failure.
        validate_seat(dict(seat, resvInfo=[]), at(day, c["start_at"]), at(day, c["end_at"]))
        records = client.own_reservations(day)
        log(f"登录、座位、规则及个人预约查询成功：{seat['labName']} / {seat['roomName']} / {seat['devName']}")
        log(f"开放 {seat['openStart']}–{seat['openEnd']}；最长 {rule.get('maxResvTime')} 分钟；签到取消时限 {rule.get('cancelTime')} 分钟")
        log(f"今天有 {len(records)} 条个人预约；该检查未提交预约")
        for r in records:
            names = ', '.join(str(d.get('devName', '')) for d in r.get('resvDevInfoList', []))
            log(f"个人预约：{names} {parse_time(r['resvBeginTime']).strftime('%H:%M')}–{parse_time(r['resvEndTime']).strftime('%H:%M')}")
        return
    with lock(args.state_dir):
        target = at(now().date(), c["submit_at"])
        seconds = (target - now()).total_seconds()
        if seconds > 90:
            raise BookingError("尚未进入预约准备窗口，请由定时器在 08:29:30 启动")
        if now() >= target:
            planned_times(c, now())
        client = Client()
        config = client.login(args.credentials)
        guard_config(config)
        while now() < target:
            time.sleep(max(0, min(1, (target - now()).total_seconds())))
        execute(client, c, args.state_dir)


if __name__ == "__main__":
    try:
        main()
    except (BookingError, OSError, ValueError, KeyError, TypeError) as exc:
        log(f"失败：{exc}")
        sys.exit(1)
