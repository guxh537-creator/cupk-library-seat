from datetime import timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from client import BookingError
from cloud_run import main, wait_for_prepare
from github_state import GitHubJournal
from reserve import execute
from test_reserve import C, NOW, FakeClient


class CloudTests(unittest.TestCase):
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
        for t in [NOW.replace(hour=7), NOW.replace(minute=32)]:
            with self.assertRaises(BookingError):
                wait_for_prepare(C, clock=lambda: t)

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
