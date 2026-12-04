import copy
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_module():
    path = ROOT / 'yys_daily.py'
    if not path.exists():
        raise AssertionError('Daily gift implementation is missing')
    spec = importlib.util.spec_from_file_location('yys_daily', path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


TASK = '6912d408ef7ea83e1a493e80'
ACT = '676a5323bd3f414f63550abd'


def task(completed=False, claimed=False, **kwargs):
    value = dict(asId=TASK, asType=4, title='日礼包', appKey='g37',
                 taskCycle=2, bdUserLevels=['V4'], hasQualification=True,
                 completed=completed, alreadyGot=claimed)
    value.update(kwargs)
    return value


class API:
    """Offline server boundary with strict response order and payload capture."""
    def __init__(self, tasks, responses=(), verified=None, logged_in=True):
        self.tasks = tasks
        self.responses = list(responses)
        self.verified = verified
        self.calls = []
        self.logged_in = logged_in
        self.reads = 0

    def post(self, path, payload):
        self.calls.append((path, copy.deepcopy(payload)))
        if path.endswith('/actInfo'):
            return ({'uid': 'fixture-user', 'actEnded': False, 'appKey': 'g37',
                     'actRoleInfo': {'appKey': 'g37', 'roleId': 'fixture-role', 'server': '15024'},
                     'moduleList': [{'asId': t['asId'], 'asType': 4, 'title': t['title'], 'appKey': 'g37'} for t in self.tasks]}
                    if self.logged_in else {'actId': ACT, 'moduleList': []})
        if path.endswith('/taskInfo'):
            self.reads += 1
            return {'taskList': self.tasks if self.reads == 1 else self.verified}
        if path.endswith(('/doActTask', '/applyTaskPrize')):
            if not self.responses:
                raise AssertionError('Unexpected extra mutation: ' + path)
            expected, result = self.responses.pop(0)
            if not path.endswith(expected):
                raise AssertionError('Unexpected mutation: ' + path)
            return result
        raise AssertionError('Unexpected endpoint: ' + path)


class DailyTests(unittest.TestCase):
    def setUp(self):
        self.m = load_module()
        self.cfg = self.m.Config(cookie='fixture=secret', xsrf_token='csrf-secret',
                                 uid='fixture-user', device_id='fixture-device')

    def test_already_claimed_makes_no_mutation(self):
        api = API([task(True, True)])
        report = self.m.run_daily(api, self.cfg, claim=True)
        self.assertEqual(report['status'], 'already_claimed')
        self.assertFalse(any(p.endswith(('/doActTask', '/applyTaskPrize')) for p, _ in api.calls))

    def test_check_mode_does_not_claim(self):
        api = API([task()])
        self.assertEqual(self.m.run_daily(api, self.cfg)['status'], 'ready')
        self.assertEqual(len(api.calls), 2)

    def test_direct_grant_is_verified_without_second_claim(self):
        api = API([task()], [('doActTask', {'completed': True, 'alreadyGot': True,
                  'grantPrizeResultList': [{'grantStatus': 200}]})], [task(True, True)])
        report = self.m.run_daily(api, self.cfg, claim=True)
        self.assertEqual(report['status'], 'claimed')
        self.assertEqual([p.rsplit('/', 1)[1] for p, _ in api.calls],
                         ['actInfo', 'taskInfo', 'doActTask', 'taskInfo'])
        self.assertEqual(api.calls[2][1], {'actId': ACT, 'asId': TASK, 'asType': 4,
                         'appKey': 'g37', 'roleId': 'fixture-role', 'server': '15024'})

    def test_completed_task_only_applies_prize(self):
        api = API([task(True, False)], [('applyTaskPrize', {})], [task(True, True)])
        self.assertEqual(self.m.run_daily(api, self.cfg, claim=True)['status'], 'claimed')
        self.assertEqual(api.calls[2][0].rsplit('/', 1)[1], 'applyTaskPrize')

    def test_do_task_then_apply_only_when_explicitly_unclaimed(self):
        api = API([task()], [('doActTask', {'completed': True, 'alreadyGot': False}),
                            ('applyTaskPrize', {})], [task(True, True)])
        self.assertEqual(self.m.run_daily(api, self.cfg, claim=True)['status'], 'claimed')

    def test_successful_grant_overrides_stale_unclaimed_flag_without_second_mutation(self):
        api = API([task()], [('doActTask', {'completed': True, 'alreadyGot': False,
                  'grantPrizeResultList': [{'grantStatus': 200}]})], [task(True, True)])
        report = self.m.run_daily(api, self.cfg, claim=True)
        self.assertEqual(report['status'], 'claimed')
        self.assertEqual([p.rsplit('/', 1)[1] for p, _ in api.calls],
                         ['actInfo', 'taskInfo', 'doActTask', 'taskInfo'])

    def test_conflicting_grant_not_confirmed_stops_without_second_mutation(self):
        api = API([task()], [('doActTask', {'completed': True, 'alreadyGot': False,
                  'grantPrizeResultList': [{'grantStatus': 200}]})], [task()])
        with self.assertRaises(self.m.UncertainError):
            self.m.run_daily(api, self.cfg, claim=True)
        self.assertEqual([p.rsplit('/', 1)[1] for p, _ in api.calls],
                         ['actInfo', 'taskInfo', 'doActTask', 'taskInfo'])

    def test_unknown_mutation_state_stops_without_second_claim(self):
        api = API([task()], [('doActTask', {})])
        with self.assertRaises(self.m.UncertainError):
            self.m.run_daily(api, self.cfg, claim=True)
        self.assertEqual(len(api.calls), 3)

    def test_unqualified_or_wrong_level_never_claims(self):
        for value in [task(hasQualification=False), task(bdUserLevels=['V5'])]:
            with self.subTest(value=value):
                api = API([value])
                self.assertEqual(self.m.run_daily(api, self.cfg, claim=True)['status'], 'not_eligible')
                self.assertEqual(len(api.calls), 2)

    def test_public_actinfo_is_not_accepted_as_logged_in(self):
        api = API([], logged_in=False)
        with self.assertRaises(self.m.AuthError):
            self.m.run_daily(api, self.cfg, claim=True)
        self.assertEqual(len(api.calls), 1)

    def test_failed_grant_cannot_be_reported_success(self):
        api = API([task()], [('doActTask', {'completed': True, 'alreadyGot': True,
                  'grantPrizeResultList': [{'grantStatus': 500}]})])
        with self.assertRaises(self.m.BusinessError):
            self.m.run_daily(api, self.cfg, claim=True)

    def test_failed_verification_cannot_be_reported_success(self):
        api = API([task()], [('doActTask', {'completed': True, 'alreadyGot': True})], [task()])
        with self.assertRaises(self.m.UncertainError):
            self.m.run_daily(api, self.cfg, claim=True)

    def test_ambiguous_tasks_stop_instead_of_claiming_twice(self):
        api = API([task(), task(asId='another-task')])
        with self.assertRaises(self.m.BusinessError):
            self.m.run_daily(api, self.cfg, claim=True)
        self.assertEqual(len(api.calls), 2)

    def test_summary_never_contains_credentials_or_identity(self):
        report = self.m.run_daily(API([task(True, True)]), self.cfg, claim=True)
        text = json.dumps(report)
        for secret in ['secret', 'fixture-user', 'fixture-role', 'fixture-device']:
            self.assertNotIn(secret, text)

    def test_client_signs_exact_bytes_and_sends_required_headers(self):
        import hashlib
        seen = []
        def send(req, timeout):
            seen.append(req)
            return b'{"code":200,"result":{},"errmsg":"OK"}'
        client = self.m.Client(self.cfg, send=send)
        client.post(self.m.TASK_INFO, {'actId': ACT, 'title': '日礼包'})
        request = seen[0]
        self.assertEqual(request.data, ('{"actId":"' + ACT + '","title":"日礼包"}').encode())
        headers = {k.lower(): v for k, v in request.header_items()}
        expected = hashlib.sha1(request.data + b'csrf-secret').hexdigest()
        self.assertEqual(headers['gl-checksum'], expected)
        self.assertEqual(headers['gl-clienttype'], '60')
        self.assertEqual(headers['cookie'], 'fixture=secret')
        self.assertEqual(headers['gl-uid'], 'fixture-user')

    def test_expired_auth_business_code_is_detected(self):
        client = self.m.Client(self.cfg, send=lambda *_: b'{"code":873,"errmsg":"secret-token"}')
        with self.assertRaises(self.m.AuthError) as caught:
            client.post(self.m.ACT_INFO, {})
        self.assertNotIn('secret-token', str(caught.exception))

    def test_credentials_may_be_read_from_cookie_but_not_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            path.write_text(json.dumps({'cookie': 'GOD_UUID=fixture-user; GL-XSRF-TOKEN=abc%2Fdef',
                                        'device_id': 'fixture-device'}), encoding='utf-8')
            cfg = self.m.Config.load(path)
            self.assertEqual(cfg.xsrf_token, 'abc/def')
            self.assertEqual(cfg.uid, 'fixture-user')
            self.assertEqual(cfg.member_level, 'V4')

    def test_invalid_config_does_not_accept_header_injection(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            path.write_text(json.dumps({'cookie': 'a=b\r\nInjected: secret', 'device_id': 'x'}), encoding='utf-8')
            with self.assertRaises(self.m.ConfigError):
                self.m.Config.load(path)

    def test_network_error_is_not_retried_or_exposed(self):
        from urllib.error import URLError
        seen = []
        def send(*args):
            seen.append(1)
            raise URLError('contains secret')
        client = self.m.Client(self.cfg, send=send)
        with self.assertRaises(self.m.NetworkError) as caught:
            client.post(self.m.DO_TASK, {})
        self.assertEqual(len(seen), 1)
        self.assertNotIn('secret', str(caught.exception))

    def test_truncated_http_response_uses_safe_network_error(self):
        from http.client import IncompleteRead
        attempts = []
        def send(*_):
            attempts.append(1)
            raise IncompleteRead(b'secret-cookie', 99)
        client = self.m.Client(self.cfg, send=send)
        with self.assertRaises(self.m.NetworkError) as caught:
            client.post(self.m.DO_TASK, {})
        self.assertEqual(attempts, [1])
        self.assertNotIn('secret-cookie', str(caught.exception))

    def test_other_api_host_cannot_receive_credentials(self):
        client = self.m.Client(self.cfg, send=lambda *_: self.fail('network must not be used'))
        with self.assertRaises(self.m.ConfigError):
            client.post('https://example.com/', {})

    def test_lock_blocks_overlapping_run_and_releases(self):
        with tempfile.TemporaryDirectory() as d:
            lock = Path(d) / 'run.lock'
            with self.m.RunLock(lock):
                with self.assertRaises(self.m.LockError):
                    with self.m.RunLock(lock):
                        self.fail('overlapping run entered')
            with self.m.RunLock(lock):
                pass

    def test_init_never_overwrites_existing_credentials(self):
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()):
            path = Path(d) / 'config.json'
            self.assertEqual(self.m.main(['--config', str(path), '--init']), 0)
            path.write_text('{"cookie":"keep-this-secret"}', encoding='utf-8')
            self.assertEqual(self.m.main(['--config', str(path), '--init']), 2)
            self.assertEqual(path.read_text(encoding='utf-8'), '{"cookie":"keep-this-secret"}')

    def test_invalid_config_produces_redacted_report_and_exit_code(self):
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out:
            path = Path(d) / 'config.json'
            path.write_text('{"cookie":"private-cookie"}', encoding='utf-8')
            self.assertEqual(self.m.main(['--config', str(path), '--claim']), 2)
            report = json.loads(path.with_name('config.last-run.json').read_text(encoding='utf-8'))
            self.assertEqual(report['error_type'], 'ConfigError')
            self.assertNotIn('private-cookie', json.dumps(report) + out.getvalue())

    def test_unknown_business_error_does_not_echo_remote_payload(self):
        client = self.m.Client(self.cfg, send=lambda *_: b'{"code":53585,"errmsg":"secret-cookie"}')
        with self.assertRaises(self.m.BusinessError) as caught:
            client.post(self.m.ACT_INFO, {})
        self.assertIn('53585', str(caught.exception))
        self.assertNotIn('secret-cookie', str(caught.exception))

    def test_monthly_task_cannot_be_selected_as_daily(self):
        api = API([task(taskCycle=7)])
        self.assertEqual(self.m.run_daily(api, self.cfg, claim=True)['status'], 'not_eligible')
        self.assertEqual(len(api.calls), 2)

    def test_missing_initial_claim_state_stops(self):
        value = task()
        del value['alreadyGot']
        api = API([value])
        with self.assertRaises(self.m.UncertainError):
            self.m.run_daily(api, self.cfg, claim=True)
        self.assertEqual(len(api.calls), 2)

    def test_config_cannot_silently_change_bound_role(self):
        self.cfg.role_id = 'different-role'
        self.cfg.server = '15024'
        api = API([task()])
        with self.assertRaises(self.m.BusinessError):
            self.m.run_daily(api, self.cfg, claim=True)
        self.assertEqual(len(api.calls), 1)

    def test_direct_grant_sequence_through_http_boundary(self):
        before = [task(), task(asId='other-level', bdUserLevels=['V5']),
                  task(asId='weekly', title='周礼包', taskCycle=3),
                  task(asId='monthly', title='月礼包', taskCycle=7)]
        after = copy.deepcopy(before)
        after[0].update(completed=True, alreadyGot=True)
        fixture = {
            'states': [before, after],
            'grant': {'asId': TASK, 'asType': 4, 'completed': True, 'alreadyGot': True,
                      'grantPrizeResultList': [{'grantStatus': 200, 'grantErrMsg': 'OK',
                                               'prizeId': 'fixture-prize', 'prizeType': 4}]},
            'request_body': {'actId': ACT, 'asId': TASK, 'asType': 4, 'appKey': 'g37',
                             'roleId': 'role-fixture', 'server': 'server-fixture'},
        }
        observed = []
        response_states = iter(fixture['states'])
        before = fixture['states'][0]
        def send(req, timeout):
            path = req.full_url.removeprefix(self.m.BASE)
            observed.append((path, json.loads(req.data)))
            if path == self.m.ACT_INFO:
                result = {'uid': 'fixture-user', 'actEnded': False, 'appKey': 'g37',
                          'actRoleInfo': {'roleId': 'role-fixture', 'server': 'server-fixture'},
                          'moduleList': [dict(asId=t['asId'], asType=4, title=t['title'], appKey='g37') for t in before]}
            elif path == self.m.TASK_INFO:
                result = {'taskList': next(response_states)}
            elif path == self.m.DO_TASK:
                self.assertEqual(json.loads(req.data), fixture['request_body'])
                result = fixture['grant']
            else:
                self.fail('Unexpected request or duplicate claim: ' + path)
            return json.dumps({'code': 200, 'errmsg': 'OK', 'result': result}).encode()
        report = self.m.run_daily(self.m.Client(self.cfg, send=send), self.cfg, claim=True)
        self.assertEqual(report['status'], 'claimed')
        self.assertEqual([p.rsplit('/', 1)[1] for p, _ in observed],
                         ['actInfo', 'taskInfo', 'doActTask', 'taskInfo'])


if __name__ == '__main__':
    unittest.main()
