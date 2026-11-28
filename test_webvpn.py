from datetime import datetime
import unittest
from unittest.mock import Mock, patch

import requests

from client import BASE_URL, BookingError, Client, TransportError
from qr_reserve import SchoolClock
from reserve import TZ
from webvpn import GATEWAY_URL, LOGIN_URL, PROXY_PREFIX, WebVPNSession


class WebVPNTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict('os.environ', {
            'CUPK_WEBVPN_ENABLED': 'true',
            'CUPK_WEBVPN_USERNAME': 'vpn-user',
            'CUPK_WEBVPN_PASSWORD': 'vpn-password',
            'CUPK_PROFILE': '',
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.login = Mock(status_code=302, headers={'Location': GATEWAY_URL})
        self.login.cookies = requests.cookies.RequestsCookieJar()
        self.login.cookies.set('vpn_sso_token', 'test-session',
                               domain='webvpn.cupk.edu.cn', path='/')
        self.response = Mock(status_code=200)
        self.response.json.return_value = {'code': 0, 'data': []}

    @patch('requests.Session.request')
    def test_login_once_and_forward_library_requests(self, request):
        request.side_effect = [self.login, self.response, self.response]
        client = Client()
        self.assertIsInstance(client.session, WebVPNSession)
        client.request('GET', 'login/publicKey')
        client.request('GET', 'reserve/resvInfo', params={'page': 1})
        self.assertEqual(request.call_count, 3)
        self.assertEqual(request.call_args_list[0].args, ('POST', LOGIN_URL))
        self.assertEqual(request.call_args_list[0].kwargs['data'], {
            'username': 'vpn-user', 'password': 'vpn-password',
            'return_to': GATEWAY_URL, 'target': '',
        })
        self.assertEqual(request.call_args_list[1].args,
                         ('GET', PROXY_PREFIX + BASE_URL + 'login/publicKey'))
        self.assertEqual(request.call_args_list[2].kwargs['params'], {'page': 1})
        for call in request.call_args_list:
            self.assertFalse(call.kwargs['allow_redirects'])

    @patch('requests.Session.request')
    def test_bad_credentials_stop_before_library_and_are_not_retried(self, request):
        request.return_value = Mock(status_code=302, headers={
            'Location': '/security/login?err=invalid+credentials'})
        with self.assertRaisesRegex(BookingError, 'WebVPN 登录未通过'):
            Client().request('GET', 'login/publicKey')
        self.assertEqual(request.call_count, 1)

    @patch('requests.Session.request')
    def test_library_post_timeout_is_not_retried(self, request):
        request.side_effect = [self.login, requests.Timeout()]
        with self.assertRaises(TransportError):
            Client().request('POST', 'phoneSeatReserve/reserve', json={'duration': 60})
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args.args,
                         ('POST', PROXY_PREFIX + BASE_URL + 'phoneSeatReserve/reserve'))
        self.assertEqual(request.call_args.kwargs['json'], {'duration': 60})

    @patch('requests.Session.request')
    def test_clock_uses_same_authenticated_transport(self, request):
        current = datetime(2026, 11, 28, 12, 0, 0, tzinfo=TZ)
        self.response.json.return_value = int(current.timestamp() * 1000)
        request.side_effect = [self.login, self.response]
        SchoolClock.sync(Client(), local_clock=lambda: current,
                         monotonic=Mock(side_effect=[100, 101, 101, 101]))
        self.assertEqual(request.call_args.args,
                         ('GET', PROXY_PREFIX + BASE_URL + 'pad/updateTime'))

    @patch('requests.Session.request')
    def test_unrelated_destination_is_rejected_before_login(self, request):
        with self.assertRaisesRegex(BookingError, '仅支持学校图书馆接口'):
            WebVPNSession().get('https://example.com/')
        request.assert_not_called()

    @patch('requests.Session.request')
    def test_missing_password_stops_before_network(self, request):
        with patch.dict('os.environ', {'CUPK_WEBVPN_PASSWORD': ''}):
            with self.assertRaisesRegex(BookingError, '必须同时提供'):
                Client().request('GET', 'login/publicKey')
        request.assert_not_called()


if __name__ == '__main__':
    unittest.main()
