"""周/月礼包使用服务端周期、资格和领取状态，不按本机日期猜测。"""
import copy
import unittest

from test_daily import API, load_module, task
from test_signin import SignAPI


class WorkflowAPI(SignAPI):
    def __init__(self, claimed=False):
        super().__init__(signed=True)
        self.tasks = [task(claimed, claimed, asId='daily'),
                      task(claimed, claimed, asId='weekly', title='周礼包', taskCycle=3),
                      task(claimed, claimed, asId='monthly', title='月礼包', taskCycle=7)]

    def post(self, path, payload):
        if path.endswith('/taskInfo'):
            self.calls.append((path, copy.deepcopy(payload)))
            return {'taskList': copy.deepcopy([t for t in self.tasks if t['asId'] in payload['asIdList']])}
        if path.endswith('/doActTask'):
            self.calls.append((path, copy.deepcopy(payload)))
            selected = next(t for t in self.tasks if t['asId'] == payload['asId'])
            selected.update(completed=True, alreadyGot=True)
            return {'completed': True, 'alreadyGot': True, 'grantPrizeResultList': [{'grantStatus': 200}]}
        return super().post(path, payload)


class PeriodicTests(unittest.TestCase):
    def setUp(self):
        self.m = load_module()
        self.cfg = self.m.Config(cookie='fixture=secret', xsrf_token='csrf-secret',
                                 uid='fixture-user', device_id='fixture-device')

    def periods(self):
        return [('weekly', '周礼包', 3), ('monthly', '月礼包', 7)]

    def test_weekly_and_monthly_direct_grants_are_independently_verified(self):
        for period, title, cycle in self.periods():
            with self.subTest(period=period):
                initial = task(asId=period, title=title, taskCycle=cycle)
                verified = dict(initial, completed=True, alreadyGot=True)
                api = API([initial], [('doActTask', {'completed': True, 'alreadyGot': True,
                           'grantPrizeResultList': [{'grantStatus': 200}]})], [verified])
                report = self.m.run_member_gift(api, self.cfg, period, claim=True)
                self.assertEqual(report['status'], 'claimed')
                self.assertEqual(report['period'], period)
                self.assertEqual([p.rsplit('/', 1)[1] for p, _ in api.calls],
                                 ['actInfo', 'taskInfo', 'doActTask', 'taskInfo'])
                self.assertEqual(api.calls[2][1]['asId'], period)
                self.assertEqual(api.calls[-1][1]['asIdList'], [period])

    def test_completed_periodic_task_only_applies_prize_once(self):
        for period, title, cycle in self.periods():
            with self.subTest(period=period):
                initial = task(True, False, asId=period, title=title, taskCycle=cycle)
                api = API([initial], [('applyTaskPrize', {})], [dict(initial, alreadyGot=True)])
                self.assertEqual(self.m.run_member_gift(api, self.cfg, period, claim=True)['status'], 'claimed')
                self.assertEqual([p.rsplit('/', 1)[1] for p, _ in api.calls],
                                 ['actInfo', 'taskInfo', 'applyTaskPrize', 'taskInfo'])

    def test_already_claimed_periodic_gifts_make_no_mutation(self):
        for period, title, cycle in self.periods():
            api = API([task(True, True, title=title, taskCycle=cycle)])
            self.assertEqual(self.m.run_member_gift(api, self.cfg, period, claim=True)['status'], 'already_claimed')
            self.assertEqual(len(api.calls), 2)

    def test_ineligible_wrong_level_or_wrong_cycle_never_submits(self):
        for period, title, cycle in self.periods():
            for override in [{'hasQualification': False}, {'bdUserLevels': ['V7']}, {'taskCycle': 2}]:
                with self.subTest(period=period, override=override):
                    value = dict(task(title=title, taskCycle=cycle), **override)
                    api = API([value])
                    self.assertEqual(self.m.run_member_gift(api, self.cfg, period, claim=True)['status'], 'not_eligible')
                    self.assertEqual(len(api.calls), 2)

    def test_duplicate_periodic_candidates_stop_before_submission(self):
        for period, title, cycle in self.periods():
            api = API([task(asId='a', title=title, taskCycle=cycle),
                       task(asId='b', title=title, taskCycle=cycle)])
            with self.assertRaises(self.m.BusinessError):
                self.m.run_member_gift(api, self.cfg, period, claim=True)
            self.assertEqual(len(api.calls), 2)

    def test_failed_periodic_verification_never_reports_success_or_retries(self):
        for period, title, cycle in self.periods():
            initial = task(title=title, taskCycle=cycle)
            api = API([initial], [('doActTask', {'completed': True, 'alreadyGot': True})], [initial])
            with self.assertRaises(self.m.UncertainError):
                self.m.run_member_gift(api, self.cfg, period, claim=True)
            self.assertEqual(len(api.calls), 4)

    def test_full_workflow_checks_each_period_without_submitting(self):
        api = WorkflowAPI()
        report = self.m.run_daily_workflow(api, self.cfg)
        self.assertEqual(report['sign_in']['status'], 'already_claimed')
        self.assertEqual([report[k]['status'] for k in ['bonus', 'weekly', 'monthly']], ['ready', 'ready', 'ready'])
        self.assertEqual(report['status'], 'ready')
        self.assertFalse(any(p.endswith(('/doActTask', '/applyTaskPrize')) for p, _ in api.calls))

    def test_full_workflow_claims_each_once_then_skips_on_second_run(self):
        api = WorkflowAPI()
        first = self.m.run_daily_workflow(api, self.cfg, claim=True)
        self.assertEqual([first[k]['status'] for k in ['bonus', 'weekly', 'monthly']], ['claimed'] * 3)
        second = self.m.run_daily_workflow(api, self.cfg, claim=True)
        self.assertEqual([second[k]['status'] for k in ['bonus', 'weekly', 'monthly']], ['already_claimed'] * 3)
        self.assertEqual([b['asId'] for p, b in api.calls if p.endswith('/doActTask')],
                         ['daily', 'weekly', 'monthly'])

    def test_unknown_weekly_state_stops_before_monthly_submission(self):
        api = WorkflowAPI(claimed=True)
        api.tasks[1].update(completed=None, alreadyGot=False)
        api.tasks[2].update(completed=False, alreadyGot=False)
        with self.assertRaises(self.m.UncertainError):
            self.m.run_daily_workflow(api, self.cfg, claim=True)
        self.assertFalse(any(p.endswith('/doActTask') for p, _ in api.calls))

    def test_unknown_period_is_rejected_before_any_request(self):
        api = API([])
        with self.assertRaises(self.m.ConfigError):
            self.m.run_member_gift(api, self.cfg, 'yearly', claim=True)
        self.assertEqual(api.calls, [])
