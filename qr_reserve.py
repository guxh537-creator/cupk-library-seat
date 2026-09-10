#!/usr/bin/env python3
"""Official seat-QR booking flow for the primary account only."""
import argparse
import base64
from datetime import timedelta
import json
import os
import sys
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding

from client import Client, BookingError, TransportError
from reserve import (ROOT, active, at, load_config, lock, log,
                     matching_existing, now, parse_time, profile_name)


class QRClient(Client):
    def login_qr(self, c):
        username, password = os.environ.get('CUPK_USERNAME'), os.environ.get('CUPK_PASSWORD')
        if not (username and password):
            path = ROOT / '.secrets/account.json'
            if path.stat().st_mode & 0o077:
                raise BookingError('账号文件权限必须为 600')
            credentials = json.loads(path.read_text())
            username, password = credentials['username'], credentials['password']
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


def duration_to_end(c, current, limits):
    day = current.date()
    if not at(day, c['submit_at']) <= current < at(day, c['latest_start_at']):
        raise BookingError('当前时间不在扫码预约窗口内')
    start = (current + timedelta(minutes=1)).replace(second=0, microsecond=0)
    end = at(day, c['end_at'])
    duration = int((end - start).total_seconds() // 60)
    minimum, maximum, interval = (limits[k] for k in ('min', 'max', 'timeInterval'))
    if any(type(v) is not int for v in (minimum, maximum, interval)) or minimum < 0 or maximum <= 0 or interval < 0:
        raise BookingError('扫码可用时长规则格式变化')
    interval = interval or 1
    minimum = minimum or interval
    # The official dropdown includes every interval and its final maximum.
    if not minimum <= duration <= maximum or (duration != maximum and (duration-minimum) % interval):
        raise BookingError('官方扫码选项无法预约到 23:00，停止提交')
    return duration, end


def execute_qr(client, c, journal, clock=now, sleeper=time.sleep):
    day = clock().date()
    records = client.own_reservations(day)
    existing = matching_existing(records, c, day)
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
    limits = client.duration()
    started = clock()
    if started.date() != day:
        raise BookingError('检查期间日期变化')
    duration, end = duration_to_end(c, started, limits)
    state = {'status': 'submitting', 'mode': 'qr', 'seat': c['seat_name'],
             'duration': duration, 'end': end.isoformat()}
    journal.save(state)
    # Persisting the claim can take time. Do not cross the selected minute.
    if clock().replace(second=0, microsecond=0) != started.replace(second=0, microsecond=0):
        state['status'] = 'aborted_before_submit'
        journal.save(state)
        raise BookingError('保存执行记录时跨越分钟，未提交，请核对后重试')
    log(f"通过官方扫码入口预约 {c['seat_name']}，时长 {duration} 分钟，目标结束 23:00")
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
            found = matching_existing(client.own_reservations(day), c, day)
            if found and started.replace(second=0, microsecond=0) <= parse_time(found['resvBeginTime']) <= (clock() + timedelta(minutes=1)).replace(second=0, microsecond=0):
                state.update(status='confirmed', reservation_id=found['resvId'])
                journal.save(state)
                log(f"已核对学校预约记录：{c['seat_name']} 至 23:00；签到时间字段：{'已有记录' if found.get('resvCheckTime') else '未记录，请查看官方页面'}")
                return
        except BookingError:
            continue
    state['status'] = 'unknown'
    journal.save(state)
    raise BookingError('未核对到结束时间为 23:00 的预约，请查看官方页面；不会重复预约')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['check', 'run'])
    args = parser.parse_args()
    if profile_name() != 'primary':
        raise BookingError('扫码程序仅用于主账号，第二账号保持停用')
    c = load_config()
    if args.command == 'run':
        from cloud_run import wait_for_prepare
        if os.environ.get('GITHUB_EVENT_NAME') != 'schedule' or os.environ.get('GITHUB_RUN_ATTEMPT') != '1':
            raise BookingError('真实提交仅允许首次定时运行')
        if os.environ.get('CUPK_ENABLED') != 'true' or os.environ.get('CUPK_FREE_ONLY') != 'true':
            raise BookingError('自动预约未启用或免费限制未确认')
        target = wait_for_prepare(c)
        while now() < target:
            time.sleep(max(0, min(1, (target-now()).total_seconds())))
        if now().date() != target.date():
            raise BookingError('等待期间日期变化')
    client = QRClient()
    client.login_qr(c)
    if args.command == 'check':
        records = client.own_reservations(now().date())
        if matching_existing(records, c, now().date()):
            log('官方外网扫码登录和个人预约查询成功；今天已有 2A096 至 23:00 的有效预约')
        elif client.scan['status'] == 0:
            available_scan(client.scan, c)
            limits = client.duration()
            log(f'官方扫码登录、座位与时长查询成功：{limits}')
        else:
            log(f"扫码登录成功，当前状态 {client.scan['status']}；不提交预约或签到")
        if os.environ.get('GITHUB_ACTIONS') == 'true':
            from github_state import GitHubJournal
            GitHubJournal(now().date()).read()
            log('GitHub 防重复记录读取成功')
        log('只读检查完成；未预约、未签到、未取消')
        return
    from github_state import GitHubJournal
    with lock(ROOT / 'state'):
        execute_qr(client, c, GitHubJournal(now().date()))


if __name__ == '__main__':
    try:
        main()
    except (BookingError, OSError, ValueError, KeyError, TypeError) as exc:
        log(f'失败：{exc}')
        sys.exit(1)
