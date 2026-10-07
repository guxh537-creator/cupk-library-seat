import copy
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from client import BookingError, TransportError
from reserve import TZ, active, at, execute, guard_config, matches, planned_times, select_seat, validate_seat

C = json.loads((Path(__file__).parent / 'config.json').read_text())
# Historical desktop-flow fixture is independent of the deployed QR target.
C.update(seat_name='2A096', seat_id=100558249, room_id=100557616)
NOW = datetime(2026, 9, 9, 8, 30, 2, tzinfo=TZ)
SEAT = {'devId': 100558249, 'devName': '2A096', 'roomId': 100557616, 'devProp': 2, 'onlyView': False,
        'resvRule': {'ruleId': 4, 'minResvTime': 60, 'maxResvTime': 870},
        'openTimes': [{'openStartTime': '08:30', 'openEndTime': '23:00'}], 'resvInfo': []}


def record(begin=None, end=None, status=1093, seat_id=100558249):
    begin = begin or at(NOW.date(), '08:31')
    end = end or at(NOW.date(), '23:00')
    return {'resvId': 123, 'resvStatus': status, 'resvBeginTime': int(begin.timestamp()*1000),
            'resvEndTime': int(end.timestamp()*1000), 'resvDevInfoList': [{'devId': seat_id}]}


class FakeClient:
    def __init__(self, records=None, mode='ok'):
        self.records = records or []
        self.mode = mode
        self.posts = 0
        self.seat = copy.deepcopy(SEAT)

    def own_reservations(self, day):
        return self.records

    def seats(self, day, room):
        return [self.seat]

    def tips(self, seat, begin):
        return {}

    def submit(self, seat, begin, end):
        self.posts += 1
        if self.mode == 'rejected':
            raise BookingError('座位已被占用')
        if self.mode == 'unknown':
            raise TransportError('提交超时')
        self.records = [record(datetime.fromisoformat(begin).replace(tzinfo=TZ), datetime.fromisoformat(end).replace(tzinfo=TZ))]
        if self.mode == 'timeout_saved':
            raise TransportError('服务端已保存但响应超时')
        if self.mode == 'mismatch':
            self.records[0]['resvDevInfoList'][0]['devId'] = 999
        return {'code': 0}


class BookingTests(unittest.TestCase):
    def run_job(self, client, state, current=NOW):
        with patch('reserve.log'):
            execute(client, C, state, clock=lambda: current, sleeper=lambda seconds: None)

    def test_next_minute_and_end(self):
        begin, end = planned_times(C, NOW)
        self.assertEqual(begin.strftime('%H:%M'), '08:31')
        self.assertEqual(end.strftime('%H:%M'), '23:00')
        self.assertEqual(planned_times(C, NOW + timedelta(minutes=1))[0].strftime('%H:%M'), '08:32')

    def test_late_and_early_are_rejected(self):
        for instant in [NOW-timedelta(minutes=1), NOW.replace(hour=22, minute=0), NOW.replace(hour=23)]:
            with self.assertRaises(BookingError):
                planned_times(C, instant)

    def test_delayed_run_reserves_remaining_day_for_each_seat(self):
        for seat_id, seat_name in [(100558249, '2A096'), (100558256, '2A103')]:
            with self.subTest(seat=seat_name), tempfile.TemporaryDirectory() as d:
                client = FakeClient()
                client.seat.update(devId=seat_id, devName=seat_name)
                original_submit = client.submit
                def submit(seat, begin, end):
                    result = original_submit(seat, begin, end)
                    client.records[0]['resvDevInfoList'][0]['devId'] = seat_id
                    return result
                client.submit = submit
                config = dict(C, seat_id=seat_id, seat_name=seat_name)
                with patch('reserve.log'):
                    execute(client, config, Path(d), clock=lambda: NOW.replace(hour=12, minute=29, second=49))
                    execute(client, config, Path(d), clock=lambda: NOW.replace(hour=15))
                self.assertEqual(client.posts, 1)
                begin = datetime.fromtimestamp(client.records[0]['resvBeginTime']/1000, TZ)
                end = datetime.fromtimestamp(client.records[0]['resvEndTime']/1000, TZ)
                self.assertEqual(begin.strftime('%H:%M'), '12:30')
                self.assertEqual(end.strftime('%H:%M'), '23:00')

    def test_last_hour_boundary_respects_minimum_duration(self):
        begin, end = planned_times(C, NOW.replace(hour=21, minute=59))
        self.assertEqual(begin.strftime('%H:%M'), '22:00')
        validate_seat(SEAT, begin, end)
        with self.assertRaises(BookingError):
            planned_times(C, NOW.replace(hour=22, minute=0))

    def test_strict_time_not_silently_adjusted(self):
        with self.assertRaises(BookingError):
            planned_times(dict(C, allow_next_minute=False), NOW)

    def test_wrong_seat_id_is_rejected(self):
        with self.assertRaises(BookingError):
            select_seat([dict(SEAT, devId=999)], C)

    def test_duration_closed_and_occupied(self):
        begin, end = planned_times(C, NOW)
        validate_seat(SEAT, begin, end)
        for seat in [dict(SEAT, onlyView=True), dict(SEAT, openTimes=[]),
                     dict(SEAT, resvRule={'minResvTime': 60, 'maxResvTime': 120}),
                     dict(SEAT, resvInfo=[{'startTime': '2026-09-09 12:00:00', 'endTime': '2026-09-09 13:00:00', 'resvStatus': 1093}])]:
            with self.assertRaises(BookingError):
                validate_seat(seat, begin, end)

    def test_expired_status_not_active(self):
        self.assertTrue(active(record()))
        for status in [16, 128, 512, 1093 | 128]:
            self.assertFalse(active(record(status=status)))

    def test_requires_exact_seat_and_times(self):
        begin, end = planned_times(C, NOW)
        self.assertTrue(matches(record(), C, begin, end))
        self.assertFalse(matches(record(seat_id=999), C, begin, end))
        self.assertFalse(matches(record(end=end-timedelta(minutes=1)), C, begin, end))

    def test_duplicate_and_other_booking_no_post(self):
        for records in [[record()], [record(seat_id=999)]]:
            client = FakeClient(records)
            with tempfile.TemporaryDirectory() as d:
                if records[0]['resvDevInfoList'][0]['devId'] == 999:
                    with self.assertRaises(BookingError): self.run_job(client, Path(d))
                else:
                    self.run_job(client, Path(d))
                self.assertEqual(client.posts, 0)

    def test_success_is_verified_and_idempotent(self):
        client = FakeClient()
        with tempfile.TemporaryDirectory() as d:
            self.run_job(client, Path(d))
            self.run_job(client, Path(d))
            self.assertEqual(client.posts, 1)
            self.assertEqual(json.loads((Path(d)/'2026-09-09.json').read_text())['status'], 'confirmed')

    def test_lost_response_can_be_confirmed(self):
        client = FakeClient(mode='timeout_saved')
        with tempfile.TemporaryDirectory() as d:
            self.run_job(client, Path(d))
            self.assertEqual(client.posts, 1)
            self.assertEqual(json.loads((Path(d)/'2026-09-09.json').read_text())['status'], 'confirmed')

    def test_unknown_rejected_or_mismatched_not_retried(self):
        for mode in ['unknown', 'rejected', 'mismatch']:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as d:
                client = FakeClient(mode=mode)
                with self.assertRaises(BookingError): self.run_job(client, Path(d))
                with self.assertRaises(BookingError): self.run_job(client, Path(d))
                self.assertEqual(client.posts, 1)

    def test_crash_before_post_prevents_later_duplicate(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d)
            (state/'2026-09-09.json').write_text('{"status":"submitting"}')
            client = FakeClient()
            with self.assertRaises(BookingError): self.run_job(client, state)
            self.assertEqual(client.posts, 0)

    def test_network_delay_crossing_deadline_never_posts(self):
        with tempfile.TemporaryDirectory() as d:
            client = FakeClient()
            moments = iter([NOW, NOW, NOW.replace(hour=22, minute=0), NOW.replace(hour=22, minute=0)])
            with self.assertRaises(BookingError):
                execute(client, C, Path(d), clock=lambda: next(moments))
            self.assertEqual(client.posts, 0)

    def test_captcha_and_new_requirements_stop(self):
        guard_config({'resvCode': '0'})
        for config in [{'resvCode': '2'}, {'needToKnow': '8,1'}, {'classKindMemoRequired': '8'}]:
            with self.assertRaises(BookingError): guard_config(config)


if __name__ == '__main__':
    unittest.main()
