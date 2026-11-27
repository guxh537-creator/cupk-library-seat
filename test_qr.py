import copy
from datetime import datetime, timedelta
import unittest
from unittest.mock import Mock, patch

from client import BookingError, TransportError
from qr_reserve import QRClient, SchoolClock, duration_to_end, execute_qr, guard_run_trigger, matching_qr, main
from reserve import TZ, load_config


class QRTests(unittest.TestCase):
    def setUp(self):
        self.c = load_config()
        self.c.update(end_earliest_at='23:00', end_latest_at='23:00')
        self.current = datetime(2026, 9, 11, 8, 30, 12, tzinfo=TZ)
        self.limits = {'min': 60, 'max': 869, 'timeInterval': 30}
        self.record = {'resvId': 123, 'resvStatus': 1029,
            'resvBeginTime': '2026-09-11 08:31:00', 'resvEndTime': '2026-09-11 23:00:00',
            'resvDevInfoList': [{'devId': self.c['seat_id']}], 'resvCheckTime': 1}
        self.client = Mock()
        self.client.scan = {'status': 0, 'openState': True, 'roomProp': 0,
                            'devInfo': [{'devName': self.c['seat_name'], 'devSn': self.c['seat_id']}]}
        self.client.duration.return_value = self.limits
        self.journal = Mock()
        self.journal.read.return_value = None

    def execute(self):
        execute_qr(self.client, self.c, self.journal, clock=lambda: self.current, sleeper=lambda _: None)

    def test_observed_evening_limit_uses_next_minute(self):
        current = self.current.replace(hour=21, minute=53, second=6)
        duration, end = duration_to_end(self.c, current, {'min': 60, 'max': 66, 'timeInterval': 5})
        self.assertEqual(duration, 66)
        self.assertEqual(end.strftime('%H:%M'), '23:00')

    @patch.dict('os.environ', {'CUPK_USERNAME': 'test-account', 'CUPK_PASSWORD': 'test-password'})
    @patch('qr_reserve.serialization.load_pem_public_key')
    def test_idle_null_status_from_school(self, public_key):
        public_key.return_value.encrypt.return_value = b'test'
        client = QRClient()
        data = {'token': 'test-token', 'status': None, 'reserveInfo': None,
                'devInfo': [{'devId': self.c['seat_id'], 'devName': self.c['seat_name']}],
                'openState': True, 'roomProp': 0}
        client.request = Mock(side_effect=[{'data': {'publicKey': 'BEGIN test', 'nonceStr': 'nonce'}}, {'data': data}])
        self.assertEqual(client.login_qr(self.c)['status'], 0)
        self.assertEqual(client.request.call_args.args, ('POST', 'phoneSeatReserve/login'))
        self.assertEqual(client.request.call_args.kwargs['json']['devSn'], str(self.c['seat_id']))

    def test_end_and_final_maximum_option(self):
        self.assertEqual(duration_to_end(self.c, self.current, self.limits)[0], 869)
        self.current = self.current.replace(minute=37)
        self.limits['max'] = 862
        self.assertEqual(duration_to_end(self.c, self.current, self.limits)[0], 862)

    def test_unavailable_exact_end(self):
        for limits in ({'min': 60, 'max': 300, 'timeInterval': 30},
                       {'min': 60, 'max': 900, 'timeInterval': 60}):
            with self.assertRaises(BookingError):
                duration_to_end(self.c, self.current, limits)

    def test_outside_window(self):
        for hour, minute in [(8, 29), (22, 0), (23, 0)]:
            with self.assertRaises(BookingError):
                duration_to_end(self.c, self.current.replace(hour=hour, minute=minute), self.limits)

    def test_existing_no_submit(self):
        self.client.own_reservations.return_value = [self.record]
        self.execute()
        self.client.submit_duration.assert_not_called()
        self.client.duration.assert_not_called()

    def test_prior_unknown_no_submit(self):
        self.client.own_reservations.return_value = []
        self.journal.read.return_value = {'status': 'unknown'}
        with self.assertRaises(BookingError): self.execute()
        self.client.submit_duration.assert_not_called()

    def test_previous_seat_scan_never_submits(self):
        self.client.own_reservations.return_value = []
        self.client.scan['devInfo'] = [{'devName': '2A096', 'devSn': 100558249}]
        with self.assertRaises(BookingError):
            self.execute()
        self.client.duration.assert_not_called()
        self.client.submit_duration.assert_not_called()

    def test_busy_scan_no_submit(self):
        self.client.own_reservations.return_value = []
        self.client.scan['status'] = 2
        with self.assertRaises(BookingError): self.execute()
        self.client.submit_duration.assert_not_called()

    def test_lost_response_verified_without_retry(self):
        self.client.own_reservations.side_effect = [[], [self.record]]
        self.client.submit_duration.side_effect = TransportError('timeout')
        self.execute()
        self.client.submit_duration.assert_called_once_with(869)
        self.assertEqual(self.journal.save.call_args.args[0]['status'], 'confirmed')

    def test_wrong_end_not_confirmed(self):
        record = copy.deepcopy(self.record)
        record['resvEndTime'] = '2026-09-11 22:59:00'
        self.client.own_reservations.side_effect = [[], [record], [record], [record]]
        with self.assertRaises(BookingError): self.execute()
        self.client.submit_duration.assert_called_once()
        self.assertEqual(self.journal.save.call_args.args[0]['status'], 'unknown')

    def test_cross_minute_before_submit(self):
        self.client.own_reservations.return_value = []
        later = self.current.replace(minute=31)
        clock = Mock(side_effect=[self.current, self.current, self.current, later])
        with self.assertRaises(BookingError):
            execute_qr(self.client, self.c, self.journal, clock=clock)
        self.client.submit_duration.assert_not_called()

    def test_today_failed_times_use_school_clock(self):
        for hour, minute, second in [(12, 28, 56), (13, 11, 44)]:
            with self.subTest(hour=hour):
                local = self.current.replace(hour=hour, minute=minute, second=second)
                school = local + timedelta(seconds=44)
                maximum = (23*60) - (school.hour*60 + school.minute + 1)
                limits = {'min': 60, 'max': maximum, 'timeInterval': 5}
                with self.assertRaises(BookingError):
                    duration_to_end(self.c, local, limits)
                self.assertEqual(duration_to_end(self.c, school, limits)[0], maximum)

    def test_duration_crossing_minute_refreshes_before_single_post(self):
        earlier = self.current.replace(minute=29, second=44)
        self.client.own_reservations.side_effect = [[], [self.record]]
        self.client.duration.side_effect = [dict(self.limits, max=870), self.limits]
        values = iter([earlier, earlier, self.current, self.current])
        clock = lambda: next(values, self.current)
        execute_qr(self.client, self.c, self.journal, clock=clock, sleeper=lambda _: None)
        self.assertEqual(self.client.duration.call_count, 2)
        self.client.submit_duration.assert_called_once_with(869)

    def test_waits_away_from_minute_edge(self):
        early = self.current.replace(minute=29, second=56)
        self.client.own_reservations.side_effect = [[], [self.record]]
        values = iter([early, early])
        sleeper = Mock()
        execute_qr(self.client, self.c, self.journal,
                   clock=lambda: next(values, self.current), sleeper=sleeper)
        sleeper.assert_called_once_with(7)
        self.client.submit_duration.assert_called_once_with(869)

    def test_manual_and_external_cannot_book(self):
        guard_run_trigger({'GITHUB_EVENT_NAME': 'schedule', 'GITHUB_RUN_ATTEMPT': '1'})
        for env in ({'GITHUB_EVENT_NAME': 'schedule', 'GITHUB_RUN_ATTEMPT': '2'},
                    {'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_RUN_ATTEMPT': '1',
                     'CUPK_TRIGGER_MODE': 'external_reserve', 'CUPK_EXTERNAL_ENABLED': 'true'}):
            with self.assertRaises(BookingError):
                guard_run_trigger(env)

    def test_flexible_end_prefers_exact_target(self):
        c = load_config()
        duration, end = duration_to_end(c, self.current, self.limits)
        self.assertEqual(duration, 869)
        self.assertEqual(end.strftime('%H:%M'), '23:00')

    def test_flexible_end_selects_nearest_official_option(self):
        c = load_config()
        # 08:31 + 870 min = 23:01; the old exact-end rule rejects this.
        duration, end = duration_to_end(c, self.current, dict(self.limits, max=900))
        self.assertEqual((duration, end.strftime('%H:%M')), (870, '23:01'))
        duration, end = duration_to_end(c, self.current, dict(self.limits, max=849))
        self.assertEqual((duration, end.strftime('%H:%M')), (849, '22:40'))

    def test_flexible_end_never_chooses_outside_window(self):
        c = load_config()
        for maximum in (848, 300):
            with self.assertRaises(BookingError):
                duration_to_end(c, self.current, dict(self.limits, max=maximum))

    def test_flexible_end_record_boundaries_and_wrong_seat(self):
        c = load_config()
        for end, accepted in [('22:39', False), ('22:40', True), ('23:00', True),
                              ('23:20', True), ('23:21', False)]:
            record = copy.deepcopy(self.record)
            record['resvEndTime'] = '2026-09-11 ' + end + ':00'
            with self.subTest(end=end):
                self.assertEqual(bool(matching_qr([record], c, self.current.date())), accepted)
        record['resvEndTime'] = '2026-09-11 23:00:00'
        record['resvDevInfoList'] = [{'devId': 0}]
        self.assertIsNone(matching_qr([record], c, self.current.date()))

    def test_flexible_actual_end_is_confirmed_and_recorded(self):
        self.c = load_config()
        record = copy.deepcopy(self.record)
        record['resvEndTime'] = '2026-09-11 22:59:00'
        self.client.own_reservations.side_effect = [[], [record]]
        self.execute()
        self.client.submit_duration.assert_called_once()
        result = self.journal.save.call_args.args[0]
        self.assertEqual(result['status'], 'confirmed')
        self.assertIn('22:59:00', result['actual_end'])


class SchoolClockTests(unittest.TestCase):
    def setUp(self):
        self.local = datetime(2026, 9, 11, 12, 28, 56, tzinfo=TZ)
        self.school = self.local + timedelta(seconds=44)
        self.client = Mock()
        self.response = self.client.session.get.return_value
        self.response.status_code = 200
        self.response.json.return_value = int(self.school.timestamp()*1000)

    def sync(self, elapsed=2):
        return SchoolClock.sync(self.client, local_clock=lambda: self.local,
                                 monotonic=Mock(side_effect=[100, 100+elapsed, 100+elapsed, 104]))

    def test_official_clock_and_monotonic_progress(self):
        clock = self.sync()
        self.assertEqual(clock(), self.school + timedelta(seconds=3))
        self.assertTrue(self.client.session.get.call_args.args[0].endswith('/pad/updateTime'))
        self.assertFalse(self.client.session.get.call_args.kwargs['allow_redirects'])

    def test_invalid_or_implausible_school_time(self):
        for value in (True, '1789100000000', {'code': 0}, 0, int((self.local+timedelta(hours=1)).timestamp()*1000)):
            with self.subTest(value=value), self.assertRaises(BookingError):
                self.response.json.return_value = value
                self.sync()

    def test_slow_time_query_and_redirect_stop(self):
        with self.assertRaises(BookingError): self.sync(elapsed=6)
        self.response.status_code = 302
        with self.assertRaises(BookingError): self.sync()


class EarlyScheduleTests(unittest.TestCase):
    def env(self, schedule):
        return {'CUPK_PROFILE': 'primary', 'GITHUB_EVENT_NAME': 'schedule',
                'GITHUB_RUN_ATTEMPT': '1', 'CUPK_ENABLED': 'true',
                'CUPK_FREE_ONLY': 'true', 'CUPK_SCHEDULE': schedule}

    def test_early_probes_exit_without_wait_or_school_login(self):
        for schedule in ('15 18 * * *', '0 19 * * *', '40 19 * * *', '45 20 * * *', '20 21 * * *', '0 22 * * *', '15 22 * * *', '10 23 * * *'):
            for hour, minute in ((4, 17), (5, 17), (8, 29)):
                current = datetime(2026, 9, 12, hour, minute, tzinfo=TZ)
                with self.subTest(schedule=schedule, current=current), \
                     patch.dict('os.environ', self.env(schedule)), \
                     patch('sys.argv', ['qr_reserve.py', 'run']), \
                     patch('qr_reserve.now', return_value=current), \
                     patch('cloud_run.wait_for_prepare') as wait, \
                     patch('qr_reserve.QRClient') as client:
                    main()
                    wait.assert_not_called()
                    client.assert_not_called()

    def test_delayed_probes_continue_through_normal_booking_guards(self):
        for schedule in ('15 18 * * *', '0 19 * * *', '40 19 * * *', '45 20 * * *', '20 21 * * *', '0 22 * * *', '15 22 * * *', '10 23 * * *'):
            for hour, minute in ((8, 30), (9, 45)):
                current = datetime(2026, 9, 12, hour, minute, tzinfo=TZ)
                with self.subTest(schedule=schedule, current=current), \
                     patch.dict('os.environ', self.env(schedule)), \
                     patch('sys.argv', ['qr_reserve.py', 'run']), \
                     patch('qr_reserve.now', return_value=current), \
                     patch('cloud_run.wait_for_prepare', return_value=current) as wait, \
                     patch('qr_reserve.QRClient', side_effect=BookingError('test stops before network')) as client:
                    with self.assertRaisesRegex(BookingError, 'test stops before network'):
                        main()
                    wait.assert_called_once()
                    client.assert_called_once()

    def test_secondary_profile_loads_secondary_config_and_credentials(self):
        with patch.dict('os.environ', {'CUPK_PROFILE': 'secondary', 'GITHUB_ACTIONS': 'false'}), \
             patch('sys.argv', ['qr_reserve.py', 'check']), \
             patch('qr_reserve.QRClient') as MockClient, \
             patch('qr_reserve.SchoolClock.sync'):
            mock_client = MockClient.return_value
            mock_client.scan = {'status': 1}
            mock_client.own_reservations.return_value = []
            main()
            mock_client.login_qr.assert_called_once()
            c_arg = mock_client.login_qr.call_args.args[0]
            self.assertEqual(c_arg['seat_name'], '2A094')
            self.assertEqual(c_arg['seat_id'], 100558247)

    def test_tertiary_profile_loads_tertiary_config_and_credentials(self):
        with patch.dict('os.environ', {'CUPK_PROFILE': 'tertiary', 'GITHUB_ACTIONS': 'false'}), \
             patch('sys.argv', ['qr_reserve.py', 'check']), \
             patch('qr_reserve.QRClient') as MockClient, \
             patch('qr_reserve.SchoolClock.sync'):
            mock_client = MockClient.return_value
            mock_client.scan = {'status': 1}
            mock_client.own_reservations.return_value = []
            main()
            mock_client.login_qr.assert_called_once()
            c_arg = mock_client.login_qr.call_args.args[0]
            self.assertEqual(c_arg['seat_name'], '2A092')
            self.assertEqual(c_arg['seat_id'], 100558245)
    def test_quaternary_profile_loads_quaternary_config_and_credentials(self):
        with patch.dict('os.environ', {'CUPK_PROFILE': 'quaternary', 'GITHUB_ACTIONS': 'false'}), \
             patch('sys.argv', ['qr_reserve.py', 'check']), \
             patch('qr_reserve.QRClient') as MockClient, \
             patch('qr_reserve.SchoolClock.sync'):
            mock_client = MockClient.return_value
            mock_client.scan = {'status': 1}
            mock_client.own_reservations.return_value = []
            main()
            mock_client.login_qr.assert_called_once()
            c_arg = mock_client.login_qr.call_args.args[0]
            self.assertEqual(c_arg['seat_name'], '3B047')
            self.assertEqual(c_arg['seat_id'], 100558566)


if __name__ == '__main__':
    unittest.main()
