import copy
from datetime import datetime
import unittest
from unittest.mock import Mock, patch

from client import BookingError, TransportError
from qr_reserve import QRClient, duration_to_end, execute_qr
from reserve import TZ, load_config


class QRTests(unittest.TestCase):
    def setUp(self):
        self.c = load_config()
        self.current = datetime(2026, 9, 11, 8, 30, 12, tzinfo=TZ)
        self.limits = {'min': 60, 'max': 869, 'timeInterval': 30}
        self.record = {'resvId': 123, 'resvStatus': 1029,
            'resvBeginTime': '2026-09-11 08:31:00', 'resvEndTime': '2026-09-11 23:00:00',
            'resvDevInfoList': [{'devId': self.c['seat_id']}], 'resvCheckTime': 1}
        self.client = Mock()
        self.client.scan = {'status': 0, 'openState': True, 'roomProp': 0,
                            'devInfo': [{'devName': '2A096', 'devSn': self.c['seat_id']}]}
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
                'devInfo': [{'devId': self.c['seat_id'], 'devName': '2A096'}],
                'openState': True, 'roomProp': 0}
        client.request = Mock(side_effect=[{'data': {'publicKey': 'BEGIN test', 'nonceStr': 'nonce'}}, {'data': data}])
        self.assertEqual(client.login_qr(self.c)['status'], 0)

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
        clock = Mock(side_effect=[self.current, self.current, later])
        with self.assertRaises(BookingError):
            execute_qr(self.client, self.c, self.journal, clock=clock)
        self.client.submit_duration.assert_not_called()


if __name__ == '__main__':
    unittest.main()
