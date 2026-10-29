from datetime import timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from client import BookingError, Client
from cloud_run import main, wait_for_prepare
from github_state import GitHubJournal
from multi_account import account_env, run_all
from reserve import execute
from test_reserve import C, NOW, FakeClient


class CloudTests(unittest.TestCase):
    def test_school_posts_are_spaced_and_not_retried(self):
        with tempfile.TemporaryDirectory() as d, patch('client.__file__', str(Path(d) / 'client.py')):
            with patch.dict('os.environ', {'CUPK_PROFILE': 'secondary'}), patch('client.time.time', return_value=1000), patch('client.time.sleep') as sleep:
                client = Client()
                with patch.object(client, '_request', return_value={'code': 0}) as request:
                    client.request('POST', 'login/user', json={})
                    client.request('POST', 'login/user', json={})
                    self.assertEqual(sleep.call_args.args[0], 10)
                    self.assertEqual(request.call_count, 2)
                with patch.object(client, '_request', side_effect=BookingError('rate limited')) as request:
                    with self.assertRaises(BookingError):
                        client.request('POST', 'login/user', json={})
                    request.assert_called_once()

    def test_waited_booking_cannot_send_a_past_start(self):
        with tempfile.TemporaryDirectory() as d, patch('client.__file__', str(Path(d) / 'client.py')):
            with patch.dict('os.environ', {'CUPK_PROFILE': 'secondary'}), patch('client.time.sleep'):
                client = Client()
                with patch.object(client, '_request') as request, self.assertRaises(BookingError):
                    client.request('POST', 'reserve', json={'resvBeginTime': '2000-01-01 08:31:00'})
                request.assert_not_called()

    def test_credentials_are_isolated_between_processes(self):
        source = {'CUPK_USERNAME': 'one', 'CUPK_PASSWORD': 'pass-one',
                  'CUPK_USERNAME_2': 'two', 'CUPK_PASSWORD_2': 'pass-two',
                  'CUPK_USERNAME_3': 'three', 'CUPK_PASSWORD_3': 'pass-three',
                  'CUPK_USERNAME_4': 'four', 'CUPK_PASSWORD_4': 'pass-four'}
        for profile, expected in [('primary', 'one'), ('secondary', 'two'), ('tertiary', 'three'), ('quaternary', 'four')]:
            env = account_env(profile, source)
            self.assertEqual(env['CUPK_USERNAME'], expected)
            self.assertEqual(env['CUPK_PASSWORD'], 'pass-' + expected)
            self.assertNotIn('CUPK_PASSWORD_2', env)
            self.assertNotIn('CUPK_USERNAME_2', env)
            self.assertNotIn('CUPK_PASSWORD_3', env)
            self.assertNotIn('CUPK_USERNAME_3', env)
            self.assertNotIn('CUPK_PASSWORD_4', env)
            self.assertNotIn('CUPK_USERNAME_4', env)
            self.assertEqual(env['CUPK_PROFILE'], profile)
        self.assertEqual(source['CUPK_USERNAME'], 'one')

    def test_missing_tertiary_credentials_never_use_another_account(self):
        with tempfile.TemporaryDirectory() as directory, patch('multi_account.ROOT', Path(directory)):
            source = {'CUPK_USERNAME': 'one', 'CUPK_PASSWORD': 'pass-one',
                      'CUPK_USERNAME_2': 'two', 'CUPK_PASSWORD_2': 'pass-two'}
            with self.assertRaises(BookingError):
                account_env('tertiary', source)

    def test_tertiary_is_not_scheduled_until_explicitly_enabled(self):
        with patch.dict('os.environ', {'CUPK_SECONDARY_ENABLED': 'true'}, clear=True), \
             patch('multi_account.run_account', return_value=True) as run:
            run_all('run')
            self.assertEqual([call.args[0] for call in run.call_args_list], ['primary', 'secondary'])

    def test_missing_quaternary_credentials_never_use_another_account(self):
        with tempfile.TemporaryDirectory() as directory, patch('multi_account.ROOT', Path(directory)):
            source = {'CUPK_USERNAME': 'one', 'CUPK_PASSWORD': 'pass-one',
                      'CUPK_USERNAME_2': 'two', 'CUPK_PASSWORD_2': 'pass-two'}
            with self.assertRaises(BookingError):
                account_env('quaternary', source)

    def test_quaternary_is_not_scheduled_until_explicitly_enabled(self):
        with patch.dict('os.environ', {'CUPK_SECONDARY_ENABLED': 'true', 'CUPK_TERTIARY_ENABLED': 'true'}, clear=True), \
             patch('multi_account.run_account', return_value=True) as run:
            run_all('run')
            self.assertEqual([call.args[0] for call in run.call_args_list], ['primary', 'secondary', 'tertiary'])

    def test_subsequent_account_failure_does_not_cancel_first(self):
        with patch('multi_account.run_account', side_effect=lambda profile, mode: profile == 'primary') as run:
            with self.assertRaises(BookingError):
                run_all('check')
            self.assertEqual([call.args[0] for call in run.call_args_list], ['primary', 'secondary', 'tertiary', 'quaternary'])

    def test_primary_failure_still_allows_subsequent_accounts_afterward(self):
        events = []
        def run(profile, mode):
            events.extend([(profile, 'start'), (profile, 'finish')])
            return profile in ('secondary', 'tertiary')
        with patch.dict('os.environ', {'CUPK_SECONDARY_ENABLED': 'true', 'CUPK_TERTIARY_ENABLED': 'true', 'CUPK_QUATERNARY_ENABLED': 'true'}), patch('multi_account.run_account', side_effect=run):
            with self.assertRaises(BookingError):
                run_all('run')
        self.assertEqual(events, [('primary', 'start'), ('primary', 'finish'),
                                  ('secondary', 'start'), ('secondary', 'finish'),
                                  ('tertiary', 'start'), ('tertiary', 'finish'),
                                  ('quaternary', 'start'), ('quaternary', 'finish')])

    def test_secondary_and_tertiary_require_their_enable_switches(self):
        with patch.dict('os.environ', {'CUPK_SECONDARY_ENABLED': 'false', 'CUPK_TERTIARY_ENABLED': 'false', 'CUPK_QUATERNARY_ENABLED': 'false'}), patch('multi_account.run_account', return_value=True) as run:
            run_all('run')
            run.assert_called_once_with('primary', 'run')

    def test_cloud_journals_keep_original_path_and_separate_accounts(self):
        urls = []
        env = {'GITHUB_REPOSITORY': 'example/library', 'GH_STATE_TOKEN': 'test', 'GITHUB_REF_NAME': 'main'}
        with patch.dict('os.environ', env), patch.object(GitHubJournal, 'request') as request:
            request.return_value.json.return_value = {'private': True, 'default_branch': 'main'}
            for profile in ('primary', 'secondary', 'tertiary', 'quaternary'):
                with patch.dict('os.environ', {'CUPK_PROFILE': profile}):
                    urls.append(GitHubJournal(NOW.date()).url)
        self.assertTrue(urls[0].endswith(f'/booking-state/{NOW.date().isoformat()}.json'))
        self.assertTrue(urls[1].endswith(f'/booking-state/secondary/{NOW.date().isoformat()}.json'))
        self.assertTrue(urls[2].endswith(f'/booking-state/tertiary/{NOW.date().isoformat()}.json'))
        self.assertTrue(urls[3].endswith(f'/booking-state/quaternary/{NOW.date().isoformat()}.json'))

    def test_early_job_waits_until_preparation(self):
        current = NOW.replace(hour=8, minute=7, second=0)
        def clock():
            return current
        def sleep(seconds):
            nonlocal current
            self.assertGreaterEqual(seconds, 0)
            self.assertLessEqual(seconds, 30)
            current += timedelta(seconds=seconds)
        target = wait_for_prepare(C, clock, sleep)
        self.assertEqual(current.strftime('%H:%M:%S'), '08:29:30')
        self.assertEqual(target.strftime('%H:%M:%S'), '08:30:00')

    def test_very_early_or_late_cloud_job_stops(self):
        for t in [NOW.replace(hour=7), NOW.replace(hour=22, minute=0)]:
            with self.assertRaises(BookingError):
                wait_for_prepare(C, clock=lambda: t)

    def test_delayed_cloud_job_does_not_wait_or_reject(self):
        current = NOW.replace(hour=12, minute=29, second=49)
        sleeper = Mock()
        target = wait_for_prepare(C, clock=lambda: current, sleeper=sleeper)
        self.assertEqual(target.strftime('%H:%M'), '08:30')
        sleeper.assert_not_called()

    def test_manual_and_rerun_cannot_submit(self):
        for event, attempt in [('workflow_dispatch', '1'), ('schedule', '2')]:
            with patch.dict('os.environ', {'GITHUB_EVENT_NAME': event, 'GITHUB_RUN_ATTEMPT': attempt}):
                with self.assertRaises(BookingError): main()

    def test_failed_persistent_claim_prevents_post(self):
        client = FakeClient()
        journal = Mock()
        journal.read.return_value = None
        journal.save.side_effect = BookingError('GitHub PUT timeout')
        with tempfile.TemporaryDirectory() as d, self.assertRaises(BookingError):
            execute(client, C, Path(d), clock=lambda: NOW, journal=journal)
        self.assertEqual(client.posts, 0)

    def test_unknown_cloud_claim_blocks_new_runner(self):
        client = FakeClient()
        journal = Mock()
        journal.read.return_value = {'status': 'unknown'}
        with tempfile.TemporaryDirectory() as d, self.assertRaises(BookingError):
            execute(client, C, Path(d), clock=lambda: NOW, journal=journal)
        self.assertEqual(client.posts, 0)

    def test_sha_conflict_is_not_retried(self):
        journal = object.__new__(GitHubJournal)
        journal.loaded, journal.sha, journal.branch = True, 'oldsha', 'main'
        journal.url = 'https://api.github.com/repos/example/library/contents/booking-state/test.json'
        journal.session = Mock()
        journal.session.request.return_value.status_code = 409
        with self.assertRaises(BookingError): journal.save({'status': 'submitting'})
        self.assertEqual(journal.session.request.call_count, 1)
        self.assertEqual(journal.session.request.call_args.kwargs['json']['sha'], 'oldsha')


if __name__ == '__main__':
    unittest.main()
