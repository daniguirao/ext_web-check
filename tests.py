"""Offline unit tests. The container smoke check reads only its own /health."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import requests


def check_health():
    response = requests.get('http://127.0.0.1:32111/health', timeout=2, allow_redirects=False)
    if response.status_code != 200 or response.json() != {'status': 'ok'}:
        raise SystemExit('health_check_failed')


if __name__ == '__main__' and sys.argv[1:] == ['--health']:
    check_health()
    raise SystemExit(0)

import app

HEADERS = {'X-API-Key': 'fixture'}
IDLE = dict(safe_to_switch=True, active_sessions=0, errors={})
RESULT = dict(Public_IP='synthetic', Local_IP='fixture', Interface='test', Location='test',
              **{'Download-Speed': 40, 'Upload-Speed': 15})


def response(state):
    return Mock(status_code=200, json=Mock(return_value=state))


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'EXT_WEB_CHECK_API_KEY': 'fixture',
                        'EXT_WEB_CHECK_API_KEY_FILE': ''}))
        self.enterContext(patch.object(app, 'measurements', app.Measurements()))
        self.http = self.enterContext(patch.object(app.requests, 'get', return_value=response(IDLE)))
        self.spawn = self.enterContext(patch.object(app.subprocess, 'Popen'))
        self.child = self.spawn.return_value
        self.child.communicate.return_value = (json.dumps(RESULT), None)
        self.child.returncode = 0
        self.child.poll.return_value = 0
        self.client = app.app.test_client()

    def post(self):
        return self.client.post('/measure', headers=HEADERS)

    def test_reads_and_health_are_passive_even_before_first_result(self):
        for _ in range(20):
            self.assertEqual(self.client.get('/health').json, {'status':'ok'})
            data = self.client.get('/').json
            self.assertIsNone(data['age_seconds'])
            self.assertIsNone(data['Download-Speed'])
        self.assertEqual(self.client.get('/measure').status_code, 405)
        self.spawn.assert_not_called()
        self.http.assert_not_called()

    def test_file_key_takes_priority_and_missing_key_disables(self):
        self.assertEqual(self.client.post('/measure', headers=HEADERS,
                         environ_overrides={'REMOTE_ADDR':'8.8.8.8'}).status_code, 403)
        self.assertEqual(self.client.post('/measure').status_code, 401)
        os.environ['EXT_WEB_CHECK_API_KEY'] = ''
        self.assertEqual(self.post().status_code, 503)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'fixture'
            os.environ['EXT_WEB_CHECK_API_KEY_FILE'] = str(path)
            self.assertEqual(self.post().status_code, 503)
            path.write_text('fixture\n')
            self.assertEqual(self.post().status_code, 200)
        self.spawn.assert_called_once()
        self.assertNotIn('EXT_WEB_CHECK_API_KEY', self.spawn.call_args.kwargs['env'])

    def test_two_posts_share_one_child_and_get_does_not_wait(self):
        started, joined = threading.Event(), threading.Event()
        def waiting(**kwargs):
            started.set()
            if not joined.wait(3):
                raise AssertionError('second caller never joined')
            return json.dumps(RESULT), None
        self.child.communicate.side_effect = waiting
        def post():
            return app.app.test_client().post('/measure', headers=HEADERS)
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(post)
            self.assertTrue(started.wait(2))
            self.assertTrue(self.client.get('/').json['running'])
            job = app.measurements.pending
            original = job.result
            def join(**kwargs):
                joined.set()
                return original(**kwargs)
            with patch.object(job, 'result', join):
                second = pool.submit(post)
                one, two = first.result(timeout=4), second.result(timeout=4)
        self.assertEqual((one.status_code, two.status_code), (200, 200))
        self.assertEqual(one.json, two.json)
        self.assertEqual(self.client.get('/').json['Upload-Speed'], 15)
        self.spawn.assert_called_once()

    def test_no_test_if_guard_unknown_or_busy(self):
        for state, code in [({},503), ({**IDLE,'errors':{'iptv':'unavailable'}},503),
                            ({**IDLE,'active_sessions':1},409), ({**IDLE,'safe_to_switch':False},409)]:
            self.http.return_value = response(state)
            self.assertEqual(self.post().status_code, code)
        self.http.side_effect = requests.Timeout('sensitive details')
        result = self.post()
        self.assertEqual(result.status_code, 503)
        self.assertNotIn('sensitive', result.get_data(as_text=True))
        self.spawn.assert_not_called()

    def test_provider_timeout_or_new_viewer_kills_child_and_keeps_last_result(self):
        good = self.post().json
        self.child.poll.return_value = None
        timed_out = subprocess.TimeoutExpired('fixture', 1)
        self.child.communicate.side_effect = [timed_out, ('',None)]
        with patch.object(app, 'time') as clock:
            clock.monotonic.side_effect = [0, 0, app.MAX_SECONDS + 1]
            result = self.post()
        self.assertEqual(result.status_code, 504)
        self.assertEqual(result.json['measured_at'], good['measured_at'])
        self.assertEqual(result.json['Upload-Speed'], 15)
        self.child.kill.assert_called_once()
        self.child.communicate.side_effect = [timed_out, ('', None)]
        self.http.side_effect = [response(IDLE), response({**IDLE, 'safe_to_switch':False})]
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(self.child.kill.call_count, 2)
        self.assertFalse(self.client.get('/').json['running'])

    def test_invalid_or_incomplete_result_cannot_replace_cache(self):
        good = self.post().json
        for output in ('malformed', '{}', json.dumps({**RESULT, 'Download-Speed':-1})):
            self.child.communicate.return_value = (output, None)
            result = self.post()
            self.assertEqual(result.status_code, 502)
            self.assertEqual(result.json['measured_at'], good['measured_at'])

    def test_external_requests_have_explicit_timeouts(self):
        self.http.return_value = response(dict(ip='fixture'))
        with patch('netifaces.gateways', return_value={}), patch('speedtest.Speedtest') as factory:
            factory.return_value.download.return_value = 40_000_000
            factory.return_value.upload.return_value = 15_000_000
            data = app.get_network_info()
        self.assertEqual(self.http.call_args.kwargs['timeout'], (2, 4))
        factory.assert_called_once_with(timeout=5, secure=True)
        self.assertEqual(data['Download-Speed'], 40)


if __name__ == '__main__':
    unittest.main()
