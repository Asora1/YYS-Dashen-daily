"""主签到和会员加赠必须分别核验；仅替换网络边界。"""
import copy
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from test_daily import API, ACT, load_module, task

PAGE = '/v1/act-web/pageConf/commonAppConfig'
INFO = '/v1/web/welfare/reward-bag/xy/get-rewardBag-infos-by-id'
APPLY = '/v1/web/welfare/reward/applyReward'
BAG = '5b557b14550f0256f7620be3'


class SignAPI(API):
    def ensure_session(self):
        pass  # 此网络边界替身代表已验证身份；真实恢复路径由 test_session 覆盖。

    def __init__(self, signed=False, verified=True, bonus_claimed=True):
        super().__init__([task(bonus_claimed, bonus_claimed)])
        self.sign_states = [signed, verified]
        self.page = {'itemList': [
            {'name': '活动ID', 'content': ACT},
            {'name': '游戏代号', 'content': 'g37'},
            {'name': '活动模块', 'itemList': [
                {'name': '福利中心签到礼包模块', 'hidden': False,
                 'ext': json.dumps({'show': True, 'type': 'DAILY', 'rewardBagId': BAG})}]}]}
        self.info_overrides = {}

    def post(self, path, payload):
        if path not in [PAGE, INFO, APPLY]:
            return super().post(path, payload)
        self.calls.append((path, copy.deepcopy(payload)))
        if path == PAGE:
            return self.page
        if path == INFO:
            return dict({'id': BAG, 'type': 3, 'hasApply': self.sign_states.pop(0)},
                        **self.info_overrides)
        return {'rewardInfoList': [{'name': 'fixture reward'}]}


class SignInTests(unittest.TestCase):
    def setUp(self):
        self.m = load_module()
        self.cfg = self.m.Config(cookie='fixture=secret', xsrf_token='csrf-secret',
                                 uid='fixture-user', device_id='fixture-device')

    def test_bonus_claimed_does_not_hide_missing_main_signin(self):
        api = SignAPI(signed=False)
        report = self.m.run_daily_workflow(api, self.cfg)
        self.assertEqual(report['status'], 'ready')
        self.assertEqual(report['sign_in']['status'], 'ready')
        self.assertEqual(report['bonus']['status'], 'already_claimed')
        self.assertFalse(any(p in [APPLY, self.m.DO_TASK, self.m.APPLY_PRIZE] for p, _ in api.calls))

    def test_main_signin_is_applied_once_then_independently_verified(self):
        api = SignAPI()
        report = self.m.run_daily_workflow(api, self.cfg, claim=True)
        self.assertEqual(report['status'], 'claimed')
        self.assertEqual(report['sign_in']['status'], 'claimed')
        self.assertEqual(report['bonus']['status'], 'already_claimed')
        self.assertEqual([p for p, _ in api.calls if p in [INFO, APPLY]], [INFO, APPLY, INFO])
        self.assertEqual(next(b for p, b in api.calls if p == APPLY),
                         {'appKey': 'g37', 'roleId': 'fixture-role', 'server': '15024',
                          'rewardBagId': BAG, 'source': 'hy_lby'})

    def test_manual_signin_is_skipped(self):
        api = SignAPI(signed=True)
        report = self.m.run_daily_workflow(api, self.cfg, claim=True)
        self.assertEqual(report['status'], 'already_claimed')
        self.assertNotIn(APPLY, [p for p, _ in api.calls])

    def test_failed_main_verification_stops_before_bonus_submission(self):
        api = SignAPI(verified=False, bonus_claimed=False)
        with self.assertRaises(self.m.UncertainError):
            self.m.run_daily_workflow(api, self.cfg, claim=True)
        self.assertEqual([p for p, _ in api.calls].count(APPLY), 1)
        self.assertNotIn(self.m.DO_TASK, [p for p, _ in api.calls])

    def test_unknown_main_state_never_submits(self):
        for value in [None, 0, 1, 'true']:
            api = SignAPI()
            api.info_overrides['hasApply'] = value
            with self.subTest(value=value), self.assertRaises(self.m.UncertainError):
                self.m.run_daily_workflow(api, self.cfg, claim=True)
            self.assertNotIn(APPLY, [p for p, _ in api.calls])

    def test_wrong_bag_or_non_daily_response_never_submits(self):
        for override in [{'id': 'another-bag'}, {'type': 4}, {'maintenance': True}]:
            api = SignAPI()
            api.info_overrides = override
            with self.subTest(override=override), self.assertRaises(self.m.GiftError):
                self.m.run_daily_workflow(api, self.cfg, claim=True)
            self.assertNotIn(APPLY, [p for p, _ in api.calls])

    def test_wrong_activity_or_game_config_never_submits(self):
        for i in [0, 1]:
            api = SignAPI()
            api.page['itemList'][i]['content'] = 'wrong'
            with self.subTest(i=i), self.assertRaises(self.m.BusinessError):
                self.m.run_daily_workflow(api, self.cfg, claim=True)
            self.assertNotIn(APPLY, [p for p, _ in api.calls])

    def test_hidden_or_missing_signin_config_fails_explicitly(self):
        for modules in [[], [{'name': '福利中心签到礼包模块', 'hidden': True}]]:
            api = SignAPI()
            api.page['itemList'][2]['itemList'] = modules
            with self.subTest(modules=modules), self.assertRaises(self.m.BusinessError):
                self.m.run_daily_workflow(api, self.cfg, claim=True)
            self.assertNotIn(APPLY, [p for p, _ in api.calls])

    def test_bound_role_mismatch_never_queries_or_applies_signin(self):
        self.cfg.role_id, self.cfg.server = 'another-role', '15024'
        api = SignAPI()
        with self.assertRaises(self.m.BusinessError):
            self.m.run_daily_workflow(api, self.cfg, claim=True)
        self.assertNotIn(INFO, [p for p, _ in api.calls])
        self.assertNotIn(APPLY, [p for p, _ in api.calls])

    def test_signin_routes_use_only_official_expected_hosts(self):
        seen = []
        def send(req, timeout):
            seen.append(req.full_url)
            return b'{"code":200,"result":{}}'
        client = self.m.Client(self.cfg, send=send)
        for path in [PAGE, INFO, APPLY, self.m.ACT_INFO]:
            client.post(path, {})
        self.assertEqual(seen, ['https://inf-act.ds.163.com'+PAGE,
                                'https://inf.ds.163.com'+INFO,
                                'https://inf.ds.163.com'+APPLY,
                                'https://inf-act.ds.163.com'+self.m.ACT_INFO])

    def test_workflow_report_does_not_include_account_or_role(self):
        report = self.m.run_daily_workflow(SignAPI(signed=True), self.cfg)
        text = json.dumps(report)
        for secret in ['fixture-user', 'fixture-role', 'fixture-device', 'secret']:
            self.assertNotIn(secret, text)

    def test_cli_check_reports_main_and_bonus_separately(self):
        from unittest.mock import patch
        api = SignAPI(signed=False)
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out:
            path = Path(d) / 'config.json'
            path.write_text(json.dumps({'cookie': 'GOD_UUID=fixture-user; GL-XSRF-TOKEN=test',
                                        'device_id': 'fixture-device'}), encoding='utf-8')
            with patch.object(self.m, 'Client', return_value=api):
                self.assertEqual(self.m.main(['--config', str(path), '--check']), 0)
            report = json.loads(path.with_name('config.last-run.json').read_text())
            self.assertEqual(report['sign_in']['status'], 'ready')
            self.assertEqual(report['bonus']['status'], 'already_claimed')
            self.assertIn('主签到：待领取', out.getvalue())
            self.assertNotIn(APPLY, [p for p, _ in api.calls])

    def test_signin_network_failure_never_falls_back_to_bonus(self):
        api = SignAPI(bonus_claimed=False)
        original = api.post
        def fail_info(path, payload):
            if path == INFO:
                raise self.m.NetworkError('fixture network failure')
            return original(path, payload)
        api.post = fail_info
        with self.assertRaises(self.m.NetworkError):
            self.m.run_daily_workflow(api, self.cfg, claim=True)
        self.assertNotIn(self.m.DO_TASK, [p for p, _ in api.calls])
