#!/usr/bin/env python3
"""Official seat-QR booking flow for an isolated account profile."""
import argparse
import base64
from datetime import datetime, timedelta
import json
import os
import sys
import time
import requests

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding

from client import BASE_URL, Client, BookingError, TransportError
from reserve import (ROOT, TZ, active, at, load_config, lock, log,
                     matches, now, parse_time, profile_name)


class SchoolClock:
    """The official header's application clock; HTTP Date is a different clock."""
    def __init__(self, server_time, anchor, monotonic=time.monotonic):
        self.server_time = server_time
        self.anchor = anchor
        self.monotonic = monotonic

    def __call__(self):
        return self.server_time + timedelta(seconds=self.monotonic() - self.anchor)

    @classmethod
    def sync(cls, client, local_clock=now, monotonic=time.monotonic):
        before = monotonic()
        try:
            response = client.session.get(BASE_URL + 'pad/updateTime',
                timeout=(5, 10), allow_redirects=False)
            if response.status_code != 200:
                raise TransportError('学校系统时间查询失败')
            stamp = response.json()
        except (requests.RequestException, ValueError):
            raise TransportError('学校系统时间查询异常，未提交预约') from None
        after = monotonic()
        if type(stamp) is not int or not 1_000_000_000_000 <= stamp < 4_000_000_000_000:
            raise BookingError('学校系统时间格式变化，未提交预约')
        if after - before > 5:
            raise BookingError('学校系统时间查询过慢，无法准确计算预约分钟')
        # Midpoint estimate has uncertainty bounded by half the round trip.
        clock = cls(datetime.fromtimestamp(stamp / 1000, TZ), (before + after) / 2, monotonic)
        local = local_clock()
        school = clock()
        offset = (school - local).total_seconds()
        if abs(offset) > 300 or school.date() != local.date():
            raise BookingError('学校与本机时间差异异常，未提交预约')
        log(f'时钟核对：本机 {local.isoformat(timespec="seconds")}；学校 {school.isoformat(timespec="seconds")}；偏差 {offset:+.1f} 秒；查询耗时 {after-before:.2f} 秒')
        return clock


class QRClient(Client):
    def login_qr(self, c):
        profile = profile_name()
        username, password = os.environ.get('CUPK_USERNAME'), os.environ.get('CUPK_PASSWORD')
        if profile == 'secondary' and not (username and password):
            username, password = os.environ.get('CUPK_USERNAME_2'), os.environ.get('CUPK_PASSWORD_2')
        elif profile == 'tertiary' and not (username and password):
            username, password = os.environ.get('CUPK_USERNAME_3'), os.environ.get('CUPK_PASSWORD_3')
        elif profile == 'quaternary' and not (username and password):
            username, password = os.environ.get('CUPK_USERNAME_4'), os.environ.get('CUPK_PASSWORD_4')
        if not (username and password):
            if profile == 'secondary':
                account_file = '.secrets/account-secondary.json'
            elif profile == 'tertiary':
                account_file = '.secrets/account-tertiary.json'
            elif profile == 'quaternary':
                account_file = '.secrets/account-quaternary.json'
            else:
                account_file = '.secrets/account.json'
            path = ROOT / account_file
            if path.exists():
                if path.stat().st_mode & 0o077:
                    raise BookingError('账号文件权限必须为 600')
                credentials = json.loads(path.read_text())
                username, password = credentials['username'], credentials['password']
            else:
                raise BookingError(f'{profile} 缺少账号凭证')
        key = self.request('GET', 'login/publicKey')['data']
        pem = key['publicKey']
        if 'BEGIN' not in pem:
            pem = '-----BEGIN PUBLIC KEY-----\n' + pem + '\n-----END PUBLIC KEY-----'
        encrypted = base64.b64encode(serialization.load_pem_public_key(pem.encode()).encrypt(
            (password + ';' + key['nonceStr']).encode(), padding.PKCS1v15())).decode()
        data = self.request('POST', 'phoneSeatReserve/login', json={
            'logonName': username, 'password': encrypted, 'devSn': str(c['seat_id']),
            'unionId': '', 'type': '', 'bind': 0})['data']
        # The official page treats null status with an available device as idle.
        if data.get('status') is None and not data.get('reserveInfo') and data.get('devInfo'):
            data['status'] = 0
        if not data.get('token') or type(data.get('status')) is not int:
            raise BookingError('扫码登录响应格式变化')
        record = data.get('reserveInfo') or {}
        if record.get('logonName') and str(record['logonName']) != username:
            raise BookingError('扫码登录身份不符')
        self.session.headers['token'] = data['token']
        self.scan = data
        self.login_finished = time.monotonic()
        return data

    def duration(self):
        # Wait before planning minutes so the school's POST spacing cannot
        # push a calculated 23:00 end into the next minute.
        time.sleep(max(0, 10 - (time.monotonic() - self.login_finished)))
        return self.request('GET', 'phoneSeatReserve/duration')['data']

    def submit_duration(self, duration):
        # Same payload as the official QR duration form; no sign/check-in request.
        return self.request('POST', 'phoneSeatReserve/reserve', json={'duration': duration})


def available_scan(scan, c):
    if scan.get('openState') is not True or scan.get('status') != 0:
        raise BookingError('扫码入口当前不允许新预约，保留已有状态')
    if scan.get('roomProp') != 0:
        raise BookingError('扫码区域规则发生变化，需先核对官方页面')
    devices = scan.get('devInfo') or []
    if len(devices) != 1 or devices[0].get('devName') != c['seat_name']:
        raise BookingError('扫码返回的座位与配置不一致')
    identifiers = [devices[0][key] for key in ('devId', 'devSn') if key in devices[0]]
    if not identifiers or any(str(value) != str(c['seat_id']) for value in identifiers):
        raise BookingError('扫码座位编号不一致')


def end_window(c, day):
    preferred = at(day, c['end_at'])
    earliest = at(day, c.get('end_earliest_at', c['end_at']))
    latest = at(day, c.get('end_latest_at', c['end_at']))
    if not earliest <= preferred <= latest:
        raise BookingError('结束时间区间配置有误')
    return earliest, preferred, latest


def matching_qr(records, c, day):
    earliest, _, latest = end_window(c, day)
    for record in records:
        if not active(record):
            continue
        begin, end = parse_time(record['resvBeginTime']), parse_time(record['resvEndTime'])
        if (at(day, c['start_at']) <= begin <= at(day, c['latest_start_at'])
                and begin < end and earliest <= end <= latest and matches(record, c, begin, end)):
            return record
    return None


def duration_to_end(c, current, limits):
    day = current.date()
    if not at(day, c['submit_at']) <= current < at(day, c['latest_start_at']):
        raise BookingError('当前时间不在扫码预约窗口内')
    start = (current + timedelta(minutes=1)).replace(second=0, microsecond=0)
    earliest, preferred, latest = end_window(c, day)
    target = int((preferred - start).total_seconds() // 60)
    minimum, maximum, interval = (limits[k] for k in ('min', 'max', 'timeInterval'))
    if any(type(v) is not int for v in (minimum, maximum, interval)) or minimum < 0 or maximum <= 0 or interval < 0:
        raise BookingError('扫码可用时长规则格式变化')
    interval = interval or 1
    minimum = minimum or interval
    # Only choose official dropdown options ending in the user's allowed window.
    low = max(1, minimum, int((earliest-start).total_seconds() // 60))
    high = min(maximum, int((latest-start).total_seconds() // 60))
    options = [d for d in range(low, high+1) if d == maximum or (d-minimum) % interval == 0]
    if not options:
        raise BookingError(f'官方扫码选项无法在 {earliest:%H:%M}–{latest:%H:%M} 结束，停止提交：学校时间 {current.isoformat(timespec="seconds")}，优先 {target} 分钟，min={minimum}, max={maximum}, interval={interval}')
    duration = min(options, key=lambda d: (abs(d-target), d))
    return duration, start + timedelta(minutes=duration)


def execute_qr(client, c, journal, clock=now, sleeper=time.sleep):
    day = clock().date()
    records = client.own_reservations(day)
    existing = matching_qr(records, c, day)
    if existing:
        journal.read()
        journal.save({'status': 'confirmed', 'mode': 'qr', 'reservation_id': existing['resvId']})
        log('已有符合要求的预约，跳过扫码提交')
        return
    previous = journal.read()
    if previous is not None:
        raise BookingError(f"今日已有执行记录（{previous.get('status')}），不重复提交")
    if any(active(r) for r in records):
        raise BookingError('今天已有其他有效预约，不取消、不新增')
    available_scan(client.scan, c)
    # Fetch options within one school-clock minute, away from its boundary.
    # These are read-only retries; reservation POST is still sent at most once.
    for _ in range(3):
        before = clock()
        if before.second >= 45 or before.second < 3:
            delay = (63 if before.second >= 45 else 3) - before.second - before.microsecond / 1e6
            sleeper(delay)
            before = clock()
        limits = client.duration()
        started = clock()
        if (before.replace(second=0, microsecond=0) == started.replace(second=0, microsecond=0)
                and 3 <= started.second < 45):
            break
    else:
        raise BookingError('时长查询连续跨越学校分钟边界，未提交预约，等待后续定时')
    if started.date() != day:
        raise BookingError('检查期间日期变化')
    duration, end = duration_to_end(c, started, limits)
    log(f'扫码时长核对：学校时间 {started.isoformat(timespec="seconds")}；min={limits["min"]}, max={limits["max"]}, interval={limits["timeInterval"]}；使用 {duration} 分钟')
    state = {'status': 'submitting', 'mode': 'qr', 'seat': c['seat_name'],
             'duration': duration, 'end': end.isoformat()}
    journal.save(state)
    # Persisting the claim can take time. Do not cross the selected minute.
    ready = clock()
    if (ready.replace(second=0, microsecond=0) != started.replace(second=0, microsecond=0)
            or ready.second >= 50):
        state['status'] = 'aborted_before_submit'
        journal.save(state)
        raise BookingError('保存执行记录时跨越分钟，未提交，请核对后重试')
    log(f"通过官方扫码入口预约 {c['seat_name']}，时长 {duration} 分钟，目标结束 {end:%H:%M}")
    try:
        client.submit_duration(duration)
    except TransportError:
        state['status'] = 'unknown'
        journal.save(state)
        log('提交响应不明，只查询结果，不重复发送')
    except BookingError:
        state['status'] = 'rejected'
        journal.save(state)
        raise
    for attempt in range(3):
        if attempt:
            sleeper(2)
        try:
            found = matching_qr(client.own_reservations(day), c, day)
            if found and started.replace(second=0, microsecond=0) <= parse_time(found['resvBeginTime']) <= (clock() + timedelta(minutes=1)).replace(second=0, microsecond=0):
                actual_end = parse_time(found['resvEndTime'])
                state.update(status='confirmed', reservation_id=found['resvId'], actual_end=actual_end.isoformat())
                journal.save(state)
                log(f"已核对学校预约记录：{c['seat_name']} 至 {actual_end:%H:%M}；签到时间字段：{'已有记录' if found.get('resvCheckTime') else '未记录，请查看官方页面'}")
                return
        except BookingError:
            continue
    state['status'] = 'unknown'
    journal.save(state)
    raise BookingError('未核对到结束时间在允许区间内的预约，请查看官方页面；不会重复预约')


def guard_run_trigger(env=None):
    env = os.environ if env is None else env
    if env.get('GITHUB_EVENT_NAME') != 'schedule' or env.get('GITHUB_RUN_ATTEMPT') != '1':
        raise BookingError('真实提交仅允许首次定时运行')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['check', 'run'])
    args = parser.parse_args()
    profile = profile_name()
    c = load_config()
    if args.command == 'run':
        from cloud_run import wait_for_prepare
        guard_run_trigger()
        if os.environ.get('CUPK_ENABLED') != 'true' or os.environ.get('CUPK_FREE_ONLY') != 'true':
            raise BookingError('自动预约未启用或免费限制未确认')
        current = now()
        schedule = os.environ.get('CUPK_SCHEDULE', '')
        log(f'定时触发表达式（UTC）：{schedule or "未提供"}；实际启动 {current.isoformat(timespec="seconds")}')
        if schedule in ('15 18 * * *', '0 19 * * *', '40 19 * * *', '45 20 * * *', '20 21 * * *', '0 22 * * *', '15 22 * * *', '10 23 * * *') and current < at(current.date(), c['submit_at']):
            log('提前触发任务在 08:30 前到达，直接退出；由后续定时接续，不等待、不登录、不预约')
            return
        target = wait_for_prepare(c)
        while now() < target:
            time.sleep(max(0, min(1, (target-now()).total_seconds())))
        if now().date() != target.date():
            raise BookingError('等待期间日期变化')
    client = QRClient()
    client.login_qr(c)
    school_clock = SchoolClock.sync(client)
    if args.command == 'check':
        records = client.own_reservations(now().date())
        existing = matching_qr(records, c, now().date())
        if existing:
            log(f'官方外网扫码登录和个人预约查询成功；今天已有 {c["seat_name"]} 至 {parse_time(existing["resvEndTime"]):%H:%M} 的有效预约')
        elif client.scan['status'] == 0:
            available_scan(client.scan, c)
            try:
                limits = client.duration()
                log(f'官方扫码登录、座位与时长查询成功：{c["seat_name"]}（{c["seat_id"]}），{limits}')
            except BookingError as exc:
                log(f'官方扫码登录与座位核对成功：{c["seat_name"]}（{c["seat_id"]}）；当前时长查询提示：{exc}')
        else:
            log(f"扫码登录成功，当前状态 {client.scan['status']}；不提交预约或签到")
        if os.environ.get('GITHUB_ACTIONS') == 'true':
            from github_state import GitHubJournal
            GitHubJournal(now().date()).read()
            log('GitHub 防重复记录读取成功')
        log('只读检查完成；未预约、未签到、未取消')
        return
    from github_state import GitHubJournal
    state_dir = ROOT / 'state' / profile if profile != 'primary' else ROOT / 'state'
    with lock(state_dir):
        execute_qr(client, c, GitHubJournal(now().date()), clock=school_clock)


if __name__ == '__main__':
    try:
        main()
    except (BookingError, OSError, ValueError, KeyError, TypeError) as exc:
        log(f'失败：{exc}')
        sys.exit(1)
