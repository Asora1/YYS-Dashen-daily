"""Exercise session recovery through the real HTTP and cookie handling boundary."""
from email.message import Message
import io
from pathlib import Path
import tempfile
import unittest
from urllib.request import HTTPSHandler, HTTPCookieProcessor, build_opener
from urllib.response import addinfourl
import json

from test_daily import load_module

USER = '/v1/web/base/mine/userInfo'
LOGIN = '/v1/web/base/login'


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.m = load_module()
        self.cfg = self.m.Config(cookie='GOD_UUID=fixture-user; GL-XSRF-TOKEN=old-token; JSESSIONID=old-session',
                                 xsrf_token='old-token', uid='fixture-user', device_id='fixture-device')
        self.calls = []

    def client(self, responses, session_path=None):
        client = self.m.Client(self.cfg, session_path=session_path)
        remaining = iter(responses)
        calls = self.calls

        class FixtureHTTPS(HTTPSHandler):
            def https_open(self, req):
                calls.append(req)
                path, code, result, cookies = next(remaining)
                if req.full_url != 'https://inf.ds.163.com' + path:
                    raise AssertionError('Unexpected request: ' + req.full_url)
                headers = Message()
                for value in cookies:
                    headers.add_header('Set-Cookie', value)
                body = json.dumps({'code': code, 'result': result}).encode()
                response = addinfourl(io.BytesIO(body), headers, req.full_url, code=200)
                response.msg = 'OK'
                return response

        client.opener = build_opener(self.m.NoRedirect(), HTTPCookieProcessor(client.cookies), FixtureHTTPS())
        return client

    def test_873_recovers_once_with_same_credentials_and_updates_headers(self):
        client = self.client([
            (USER, 873, {}, []),
            (LOGIN, 200, {'user': {'uid': 'fixture-user'}}, [
                'JSESSIONID=new-session; Domain=.ds.163.com; Path=/; Secure; HttpOnly',
                'GL-XSRF-TOKEN=new%2Ftoken; Domain=.ds.163.com; Path=/; Secure']),
            (USER, 200, {'user': {'uid': 'fixture-user'}}, [])])
        client.ensure_session()
        self.assertEqual(len(self.calls), 3)
        request = self.calls[-1]
        headers = {k.lower(): v for k, v in request.header_items()}
        self.assertIn('JSESSIONID=new-session', headers['cookie'])
        self.assertNotIn('old-session', headers['cookie'])
        self.assertEqual(headers['gl-x-xsrf-token'], 'new/token')
        self.assertEqual(headers['gl-checksum'], self.m.hashlib.sha1(b'{}new/token').hexdigest())

    def test_valid_session_does_not_attempt_login(self):
        client = self.client([(USER, 200, {'user': {'uid': 'fixture-user'}}, [])])
        client.ensure_session()
        self.assertEqual(len(self.calls), 1)

    def test_failed_recovery_is_not_retried(self):
        client = self.client([(USER, 873, {}, []), (LOGIN, 873, {}, [])])
        with self.assertRaises(self.m.AuthError):
            client.ensure_session()
        self.assertEqual(len(self.calls), 2)

    def test_wrong_account_is_rejected_without_persisting_cookies(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.session.cookies'
            client = self.client([(USER, 873, {}, []),
                                  (LOGIN, 200, {'user': {'uid': 'other-user'}},
                                   ['JSESSIONID=wrong-session; Domain=.ds.163.com; Path=/'])], path)
            with self.assertRaises(self.m.AuthError):
                client.ensure_session()
            self.assertFalse(path.exists())

    def test_restored_session_survives_restart_and_config_change_invalidates_cache(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.session.cookies'
            client = self.client([(USER, 873, {}, []),
                                  (LOGIN, 200, {'user': {'uid': 'fixture-user'}},
                                   ['JSESSIONID=new-session; Domain=.ds.163.com; Path=/; Secure']),
                                  (USER, 200, {'user': {'uid': 'fixture-user'}}, [])], path)
            client.ensure_session()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.calls.clear()
            restarted = self.client([(USER, 200, {'user': {'uid': 'fixture-user'}}, [])], path)
            restarted.ensure_session()
            self.assertIn('JSESSIONID=new-session', self.calls[0].get_header('Cookie'))
            self.cfg.cookie += '; manualUpdate=yes'
            self.calls.clear()
            updated = self.client([(USER, 200, {'user': {'uid': 'fixture-user'}}, [])], path)
            updated.ensure_session()
            self.assertIn('JSESSIONID=old-session', self.calls[0].get_header('Cookie'))
            self.assertIn('manualUpdate=yes', self.calls[0].get_header('Cookie'))

    def test_no_login_on_unrelated_auth_errors(self):
        client = self.client([(USER, 805, {}, [])])
        with self.assertRaises(self.m.AuthError):
            client.ensure_session()
        self.assertEqual(len(self.calls), 1)

    def test_foreign_cookie_domains_are_not_retained(self):
        client = self.client([(USER, 200, {'user': {'uid': 'fixture-user'}},
                               ['leak=secret; Domain=example.com; Path=/'])])
        client.ensure_session()
        self.assertFalse(any(c.name == 'leak' for c in client.cookies))

    def test_conflicting_explicit_token_is_reported_before_network(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            path.write_text(json.dumps({'cookie': 'GOD_UUID=u; GL-XSRF-TOKEN=fresh',
                                        'uid': 'u', 'xsrf_token': 'stale', 'device_id': 'd'}))
            with self.assertRaises(self.m.ConfigError):
                self.m.Config.load(path)
