#!/usr/bin/env python3
"""网易大神阴阳师会员日礼包。Python 3.10+，仅使用标准库。"""
from __future__ import annotations

import argparse
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
from http.client import HTTPException
from http.cookiejar import Cookie, DefaultCookiePolicy, MozillaCookieJar
from http.cookies import SimpleCookie, CookieError
import json
import os
from pathlib import Path
import re
import socket
import ssl
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import unquote
from urllib.request import HTTPRedirectHandler, HTTPCookieProcessor, Request, build_opener, HTTPSHandler

BASE = 'https://inf-act.ds.163.com'
ACT_INFO = '/v1/act-web/module/common/actInfo'
TASK_INFO = '/v1/act-web/module/task/taskInfo'
DO_TASK = '/v1/act-web/module/task/doActTask'
APPLY_PRIZE = '/v1/act-web/module/task/applyTaskPrize'
PAGE_CONFIG = '/v1/act-web/pageConf/commonAppConfig'
SIGN_INFO = '/v1/web/welfare/reward-bag/xy/get-rewardBag-infos-by-id'
SIGN_APPLY = '/v1/web/welfare/reward/applyReward'
SIGN_PATHS = {SIGN_INFO, SIGN_APPLY}
USER_INFO = '/v1/web/base/mine/userInfo'
SESSION_LOGIN = '/v1/web/base/login'
ACCOUNT_PATHS = {USER_INFO, SESSION_LOGIN}
ALLOWED_PATHS = {ACT_INFO, TASK_INFO, DO_TASK, APPLY_PRIZE, PAGE_CONFIG, *SIGN_PATHS, *ACCOUNT_PATHS}
YYS_PAGE_ID = '6764ebaa0ed0a42837b521b2'
DEFAULT_ACT = '676a5323bd3f414f63550abd'
GIFT_PERIODS = {'daily': ('日礼包', 2), 'weekly': ('周礼包', 3), 'monthly': ('月礼包', 7)}
SCRIPT_DIR = Path(__file__).resolve().parent
BEIJING = timezone(timedelta(hours=8))


class GiftError(Exception):
    exit_code = 5


class ConfigError(GiftError):
    exit_code = 2


class AuthError(GiftError):
    exit_code = 3

    def __init__(self, message: str, business_code=None):
        super().__init__(message)
        self.business_code = business_code


class NetworkError(GiftError):
    exit_code = 4


class BusinessError(GiftError):
    exit_code = 5


class UncertainError(GiftError):
    exit_code = 6


class LockError(GiftError):
    exit_code = 7


def now() -> str:
    return datetime.now(BEIJING).isoformat(timespec='seconds')


def read_cookie(text: str) -> dict[str, str]:
    if not isinstance(text, str) or not text.strip() or '\r' in text or '\n' in text:
        raise ConfigError('cookie 不能为空，也不能包含换行；只粘贴 Cookie 请求头的值。')
    try:
        cookies = SimpleCookie()
        cookies.load(text)
    except CookieError:
        raise ConfigError('Cookie 格式无法识别。') from None
    if not cookies:
        raise ConfigError('Cookie 格式无法识别。')
    return {key: unquote(value.value) for key, value in cookies.items()}


@dataclass(repr=False)
class Config:
    cookie: str = field(repr=False)
    xsrf_token: str = field(repr=False)
    uid: str = field(repr=False)
    device_id: str = field(repr=False)
    activity_id: str = DEFAULT_ACT
    member_level: str = 'V4'
    role_id: str = ''
    server: str = ''
    timeout: float = 20

    @classmethod
    def load(cls, path: Path) -> Config:
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            raise ConfigError('找不到配置文件；先运行 --init，再填写本机凭证。') from None
        except (OSError, UnicodeError, ValueError):
            raise ConfigError('配置文件无法读取或不是有效 JSON，请检查引号和逗号。') from None
        if not isinstance(data, dict):
            raise ConfigError('配置文件必须是 JSON 对象。')
        for key in ['cookie', 'xsrf_token', 'uid', 'device_id', 'activity_id',
                    'member_level', 'role_id', 'server']:
            if key in data and not isinstance(data[key], str):
                raise ConfigError('配置字段 ' + key + ' 必须是字符串。')
        cookie = data.get('cookie', '').strip()
        values = read_cookie(cookie)
        try:
            cfg = cls(cookie=cookie,
                      xsrf_token=data.get('xsrf_token', '').strip() or values.get('GL-XSRF-TOKEN', ''),
                      uid=data.get('uid', '').strip() or values.get('GOD_UUID', ''),
                      device_id=data.get('device_id', '').strip(),
                      activity_id=data.get('activity_id', DEFAULT_ACT).strip(),
                      member_level=data.get('member_level', 'V4').strip().upper(),
                      role_id=data.get('role_id', '').strip(), server=data.get('server', '').strip(),
                      timeout=float(data.get('timeout', 20)))
        except (ValueError, TypeError):
            raise ConfigError('timeout 必须是 1 至 120 秒的数字。') from None
        for field_name, cookie_name in [('uid', 'GOD_UUID'), ('xsrf_token', 'GL-XSRF-TOKEN')]:
            if cookie_name in values and getattr(cfg, field_name) != values[cookie_name]:
                raise ConfigError(field_name + ' 与 Cookie 不一致；同步更新或留空从 Cookie 读取。')
        for key in ['cookie', 'xsrf_token', 'uid', 'device_id']:
            value = getattr(cfg, key)
            if not value or any(ord(c) < 32 or ord(c) > 126 for c in value):
                raise ConfigError(key + ' 缺失或包含无效字符；请从已登录请求中重新复制。')
        if not re.fullmatch(r'[0-9a-f]{24}', cfg.activity_id):
            raise ConfigError('activity_id 必须是 24 位活动 ID。')
        if not re.fullmatch(r'V[1-7]', cfg.member_level):
            raise ConfigError('member_level 必须为 V1 至 V7。')
        if bool(cfg.role_id) != bool(cfg.server):
            raise ConfigError('role_id 和 server 必须同时填写，或同时留空。')
        if not 1 <= cfg.timeout <= 120:
            raise ConfigError('timeout 必须是 1 至 120 秒。')
        return cfg


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Cookie 只发给固定 API 主机，不允许转发到重定向目标。
        return None


class Client:
    def __init__(self, config: Config, send=None, session_path: Path | None = None):
        self.config = config
        self.session_path = session_path
        self.session_verified = False
        self.cookie_domains = {'.ds.163.com', 'ds.163.com', 'inf.ds.163.com', 'inf-act.ds.163.com'}
        self.cookies = MozillaCookieJar(policy=DefaultCookiePolicy(allowed_domains=list(self.cookie_domains)))
        self.fingerprint = hashlib.sha256(json.dumps(
            [config.cookie, config.uid, config.xsrf_token, config.device_id],
            separators=(',', ':')).encode()).hexdigest()
        seed = SimpleCookie()
        seed.load(config.cookie)
        for name, value in seed.items():
            self.cookies.set_cookie(Cookie(0, name, value.coded_value, None, False,
                                           '.ds.163.com', True, True, '/', True, True,
                                           None, True, None, None, {}))
        self._load_session()
        self.opener = build_opener(NoRedirect(), HTTPCookieProcessor(self.cookies),
                                   HTTPSHandler(context=ssl.create_default_context()))
        self.send = send or self._send

    def _load_session(self):
        if self.session_path is None or not self.session_path.exists():
            return
        try:
            lines = self.session_path.read_text(encoding='utf-8').splitlines()
            if '# yys-config-fingerprint: ' + self.fingerprint not in lines[:3]:
                return  # 手工更新凭证后，不允许旧缓存覆盖新配置。
            self.cookies.clear()
            self.cookies.load(self.session_path, ignore_discard=True, ignore_expires=False)
            if any(c.domain not in self.cookie_domains for c in self.cookies):
                raise ValueError('invalid cookie domain')
        except (OSError, UnicodeError, ValueError):
            raise ConfigError('会话缓存无法读取；移除对应 .session.cookies 文件后重试。') from None

    def _save_session(self):
        if self.session_path is None or not self.session_verified:
            return
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.session_path.parent, prefix='.yys-session-',
                                             delete=False) as f:
                temp = Path(f.name)
            self.cookies.save(temp, ignore_discard=True, ignore_expires=False)
            text = temp.read_text(encoding='utf-8')
            first, rest = text.split('\n', 1)
            temp.write_text(first + '\n# yys-config-fingerprint: ' + self.fingerprint + '\n' + rest,
                            encoding='utf-8')
            os.chmod(temp, 0o600)
            os.replace(temp, self.session_path)
        except (OSError, UnicodeError, ValueError):
            raise ConfigError('无法保存会话缓存，请检查配置目录权限。') from None
        finally:
            if temp is not None and temp.exists():
                temp.unlink()

    def _verify_identity(self, result: dict):
        user = result.get('user')
        if not isinstance(user, dict) or str(user.get('uid', '')) != self.config.uid:
            raise AuthError('恢复的登录身份与配置不一致，停止操作。')

    def ensure_session(self):
        try:
            result = self.post(USER_INFO, {})
        except AuthError as error:
            if error.business_code != 873:
                raise
            # 按官方页面流程恢复一次会话；这不是签到/领奖请求重试。
            self._verify_identity(self.post(SESSION_LOGIN, {}))
            result = self.post(USER_INFO, {})
        self._verify_identity(result)
        self.session_verified = True
        self._save_session()

    def _send(self, request: Request, timeout: float) -> bytes:
        with self.opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise NetworkError('HTTP 状态异常，未自动重试。')
            return response.read()

    def post(self, path: str, payload: dict) -> dict:
        if path not in ALLOWED_PATHS:
            raise ConfigError('请求不在允许的大神接口列表中。')
        text = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        cfg = self.config
        base = 'https://inf.ds.163.com' if path in SIGN_PATHS | ACCOUNT_PATHS else BASE
        request = Request(base + path, data=text.encode('utf-8'), method='POST')
        self.cookies.add_cookie_header(request)
        values = read_cookie(request.get_header('Cookie', ''))
        token = values.get('GL-XSRF-TOKEN', cfg.xsrf_token)
        uid = values.get('GOD_UUID', cfg.uid)
        if uid != cfg.uid:
            raise AuthError('会话 Cookie 的身份与配置不一致，停止操作。')
        headers = {
            'Content-Type': 'application/json;charset=UTF-8',
            'Accept': 'application/json',
            'User-Agent': 'Mozilla/5.0',
            'Origin': 'https://vip.ds.163.com',
            'Referer': 'https://vip.ds.163.com/',
            'GL-ClientType': '60',
            'GL-DeviceId': cfg.device_id,
            'GL-Uid': uid,
            'GL-X-XSRF-TOKEN': token,
            'GL-CheckSum': hashlib.sha1((text + token).encode('utf-8')).hexdigest(),
        }
        for name, value in headers.items():
            request.add_header(name, value)
        try:
            raw = self.send(request, cfg.timeout)
        except HTTPError as error:
            if error.code in (401, 403):
                raise AuthError('请求被拒绝（HTTP 401/403）；检查登录凭证，也可能是访问限制。') from None
            raise NetworkError('HTTP 请求失败（状态码 ' + str(error.code) + '），未自动重试。') from None
        except (URLError, TimeoutError, socket.timeout, OSError, HTTPException):
            raise NetworkError('网络请求失败或超时，结果可能不明；未自动重试，请下次先查询任务状态。') from None
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError):
            raise BusinessError('接口返回非 JSON 数据，无法确认结果。') from None
        if not isinstance(data, dict):
            raise BusinessError('接口响应结构异常。')
        code = data.get('code')
        if code in (873, 802, 805):
            raise AuthError('登录或会话校验未通过；若会话恢复仍失败，请重新登录并更新凭证。', code)
        if code != 200:
            safe_code = str(code) if type(code) is int else '未知'
            # 不将远端原始 errmsg、响应体或请求凭证写入日志。
            raise BusinessError('接口业务失败，业务码 ' + safe_code + '；没有重复提交。')
        result = data.get('result')
        if not isinstance(result, dict):
            raise BusinessError('接口缺少有效 result，无法确认结果。')
        self._save_session()
        return result


def check_grant(result: dict) -> None:
    grants = result.get('grantPrizeResultList', [])
    if not isinstance(grants, list):
        raise UncertainError('发奖响应结构异常，请先在网页核对结果。')
    if any(not isinstance(g, dict) or g.get('grantStatus') != 200 for g in grants):
        raise BusinessError('服务端返回发奖失败；请在网页检查奖励，不会重复提交。')


def read_tasks(client, payload: dict) -> list[dict]:
    result = client.post(TASK_INFO, payload)
    tasks = result.get('taskList')
    if not isinstance(tasks, list) or any(not isinstance(t, dict) for t in tasks):
        raise BusinessError('任务列表格式异常，停止领取。')
    return tasks


def validate_activity(act: dict, config: Config) -> dict:
    if not act.get('uid'):
        raise AuthError('活动接口只返回公共配置，没有登录身份，请更新凭证。')
    if act.get('actEnded') is not False or act.get('appKey') != 'g37':
        raise BusinessError('活动已结束或不是阴阳师活动，停止领取。')
    role = act.get('actRoleInfo')
    if not isinstance(role, dict) or not role.get('roleId') or not role.get('server'):
        raise BusinessError('未找到当前活动绑定角色，请先在福利网页选择角色。')
    if config.role_id and (str(role['roleId']) != config.role_id or str(role['server']) != config.server):
        raise BusinessError('配置角色与活动当前绑定角色不一致；脚本不会自动切换角色。')
    return role


def run_daily(client, config: Config, claim: bool = False) -> dict:
    """会员等级加赠礼包；与主签到分别处理。"""
    return run_member_gift(client, config, 'daily', claim)


def run_member_gift(client, config: Config, period: str, claim: bool = False) -> dict:
    if period not in GIFT_PERIODS:
        raise ConfigError('不支持的会员礼包周期。')
    title, cycle = GIFT_PERIODS[period]
    report = {'time': now(), 'mode': 'claim' if claim else 'check',
              'member_level': config.member_level, 'period': period, 'status': 'not_eligible'}
    act = client.post(ACT_INFO, {'actId': config.activity_id})
    role = validate_activity(act, config)
    modules = act.get('moduleList')
    if not isinstance(modules, list):
        raise BusinessError('活动模块列表异常。')
    ids = list(dict.fromkeys(m['asId'] for m in modules if isinstance(m, dict)
                            and m.get('asType') == 4 and m.get('title') == title
                            and m.get('appKey') == 'g37' and isinstance(m.get('asId'), str)))
    if not ids:
        return report
    payload = {'actId': config.activity_id, 'asIdList': ids, 'asType': 4,
               'appKey': 'g37', 'roleId': str(role['roleId']), 'server': str(role['server'])}
    tasks = read_tasks(client, payload)
    candidates = [t for t in tasks if t.get('asId') in ids and t.get('asType') == 4
                  and t.get('taskCycle') == cycle and t.get('appKey') == 'g37'
                  and t.get('title') == title
                  and isinstance(t.get('bdUserLevels'), list)
                  and config.member_level in t['bdUserLevels']]
    if not candidates:
        return report
    if len(candidates) != 1:
        raise BusinessError('该等级对应多个' + title + '，无法唯一选择，停止领取。')
    task = candidates[0]
    report['task_id'] = task['asId']
    if task.get('hasQualification') is not True:
        return report
    if task.get('alreadyGot') is True:
        report['status'] = 'already_claimed'
        return report
    if type(task.get('alreadyGot')) is not bool or type(task.get('completed')) is not bool:
        raise UncertainError('任务完成或领取状态缺失，停止操作。')
    if not claim:
        report['status'] = 'ready'
        return report
    body = {'actId': config.activity_id, 'asId': task['asId'], 'asType': 4,
            'appKey': 'g37', 'roleId': str(role['roleId']), 'server': str(role['server'])}
    completed, got = task['completed'], task['alreadyGot']
    direct_grant = False
    if not completed:
        result = client.post(DO_TASK, body)
        check_grant(result)
        completed, got = result.get('completed'), result.get('alreadyGot')
        # 发奖证据优先于可能滞后的状态字段；只进行只读核验，禁止二次提交。
        direct_grant = bool(result.get('grantPrizeResultList')) or bool(result.get('winPrizeList'))
        if not direct_grant and (completed is not True or type(got) is not bool):
            raise UncertainError('提交后任务状态不明确；停止操作，请先在网页查询。')
    if not direct_grant and completed and got is False:
        result = client.post(APPLY_PRIZE, body)
        check_grant(result)
    # 自动发奖时不再调用 applyTaskPrize。无论哪条分支，都独立核验任务。
    verify_payload = dict(payload, asIdList=[task['asId']])
    verified = [t for t in read_tasks(client, verify_payload) if t.get('asId') == task['asId']]
    if len(verified) != 1 or verified[0].get('completed') is not True or verified[0].get('alreadyGot') is not True:
        raise UncertainError('已提交，但再次查询尚未确认已领取；不重复提交，请在网页核对。')
    report['status'] = 'claimed'
    return report


def discover_sign_bag(client, config: Config) -> str:
    page = client.post(PAGE_CONFIG, {'id': YYS_PAGE_ID})
    items = page.get('itemList')
    if not isinstance(items, list) or any(not isinstance(i, dict) for i in items):
        raise BusinessError('主签到页面配置结构异常。')

    def one(values, name):
        matches = [i for i in values if isinstance(i, dict) and i.get('name') == name
                   and i.get('hidden') is not True]
        if len(matches) != 1:
            raise BusinessError('无法唯一识别主签到页面配置：' + name)
        return matches[0]

    if (one(items, '活动ID').get('content') != config.activity_id
            or one(items, '游戏代号').get('content') != 'g37'):
        raise BusinessError('主签到页面与当前活动或游戏不匹配，停止操作。')
    modules = one(items, '活动模块').get('itemList')
    if not isinstance(modules, list):
        raise BusinessError('主签到模块配置异常。')
    module = one(modules, '福利中心签到礼包模块')
    try:
        ext = json.loads(module.get('ext', ''))
    except (ValueError, TypeError):
        raise BusinessError('主签到配置不是有效 JSON。') from None
    if not isinstance(ext, dict) or ext.get('show') is not True or ext.get('type') != 'DAILY':
        raise BusinessError('当前页面没有启用每日主签到，停止操作。')
    bag_id = ext.get('rewardBagId')
    if not isinstance(bag_id, str) or not re.fullmatch(r'[0-9a-f]{24}', bag_id):
        raise BusinessError('主签到礼包标识无效。')
    return bag_id


def read_sign_state(client, payload: dict) -> bool:
    info = client.post(SIGN_INFO, payload)
    if info.get('id') != payload['rewardBagId'] or info.get('type') != 3:
        raise BusinessError('主签到响应的礼包或周期不匹配。')
    if info.get('maintenance') is True:
        raise BusinessError('主签到系统维护中，未提交领取。')
    if type(info.get('hasApply')) is not bool:
        raise UncertainError('主签到领取状态不明确，停止操作。')
    return info['hasApply']


def run_sign_in(client, config: Config, claim: bool = False) -> dict:
    act = client.post(ACT_INFO, {'actId': config.activity_id})
    role = validate_activity(act, config)
    bag_id = discover_sign_bag(client, config)
    payload = {'rewardBagId': bag_id, 'roleId': str(role['roleId']), 'server': str(role['server'])}
    if read_sign_state(client, payload):
        return {'status': 'already_claimed'}
    if not claim:
        return {'status': 'ready'}
    client.post(SIGN_APPLY, dict(payload, appKey='g37', source='hy_lby'))
    if not read_sign_state(client, payload):
        raise UncertainError('主签到已提交，但再次查询尚未确认完成；不重复提交，请在网页核对。')
    return {'status': 'claimed'}


def run_daily_workflow(client, config: Config, claim: bool = False) -> dict:
    report = {'time': now(), 'mode': 'claim' if claim else 'check',
              'member_level': config.member_level}
    report['sign_in'] = run_sign_in(client, config, claim)
    report['bonus'] = run_daily(client, config, claim)
    report['weekly'] = run_member_gift(client, config, 'weekly', claim)
    report['monthly'] = run_member_gift(client, config, 'monthly', claim)
    statuses = [report[key]['status'] for key in ['sign_in', 'bonus', 'weekly', 'monthly']]
    report['status'] = ('ready' if 'ready' in statuses else
                        'claimed' if 'claimed' in statuses else 'already_claimed')
    return report


class RunLock(AbstractContextManager):
    def __init__(self, path: Path):
        self.path = path
        self.file = None

    def __enter__(self):
        self.file = self.path.open('a+b')
        self.file.seek(0, 2)
        if self.file.tell() == 0:
            self.file.write(b'0')
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            self.file = None
            raise LockError('已有实例使用此配置运行，本次跳过。') from None
        return self

    def __exit__(self, *exc):
        if self.file is not None:
            try:
                self.file.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
            finally:
                self.file.close()
        return False


TEMPLATE = {
    'cookie': '', 'device_id': '', 'uid': '', 'xsrf_token': '',
    'activity_id': DEFAULT_ACT, 'member_level': 'V4',
    'role_id': '', 'server': '', 'timeout': 20,
}

MESSAGES = {
    'claimed': '日礼包领取成功，已再次查询确认。',
    'already_claimed': '日礼包已领取，本次跳过。',
    'ready': '日礼包未领取；本次仅检查，使用 --claim 才会提交。',
    'not_eligible': '未找到符合配置等级及资格的日礼包，本次未提交。',
}


def save_report(path: Path, report: dict) -> None:
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.yys-report-', delete=False) as f:
            temp = Path(f.name)
            json.dump(report, f, ensure_ascii=False, indent=2)
            f.write('\n')
        os.replace(temp, path)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='阴阳师主签到、日加赠、周/月礼包：默认仅检查，--claim 分别领取并核验。')
    parser.add_argument('--config', type=Path, default=SCRIPT_DIR / 'config.json', help='本机 JSON 凭证配置路径')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--claim', action='store_true', help='领取主签到及符合条件的日/周/月礼包')
    mode.add_argument('--check', action='store_true', help='仅查询状态（默认）')
    mode.add_argument('--init', action='store_true', help='创建空白 config.json，不联网，不覆盖已有文件')
    args = parser.parse_args(argv)
    config_path = args.config.resolve()
    if args.init:
        try:
            # 只创建新文件；POSIX 下文件权限为 600。
            fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(TEMPLATE, f, ensure_ascii=False, indent=2)
                f.write('\n')
        except FileExistsError:
            print('配置文件已存在，没有覆盖。')
            return 2
        except OSError:
            print('无法创建配置，请确认父目录存在且可写。')
            return 2
        print('已创建空白配置：' + str(config_path))
        print('填写凭证后先运行 --check；完整凭证仅保存在本机。')
        return 0
    report_path = config_path.with_name(config_path.stem + '.last-run.json')
    try:
        with RunLock(config_path.with_name(config_path.name + '.lock')):
            try:
                config = Config.load(config_path)
                client = Client(config, session_path=config_path.with_name(config_path.stem + '.session.cookies'))
                client.ensure_session()
                report = run_daily_workflow(client, config, claim=args.claim)
                report['exit_code'] = 0
                labels = {'claimed': '本次领取并核验成功', 'already_claimed': '今天已领取',
                          'ready': '待领取（仅查询）', 'not_eligible': '无符合配置等级及资格的礼包'}
                message = ('主签到：' + labels[report['sign_in']['status']] + '；'
                           + config.member_level + ' 日加赠：' + labels[report['bonus']['status']] + '；'
                           + '周礼包：' + labels[report['weekly']['status']] + '；'
                           + '月礼包：' + labels[report['monthly']['status']] + '。')
            except GiftError as error:
                report = {'time': now(), 'status': 'error', 'error_type': type(error).__name__,
                          'message': str(error), 'exit_code': error.exit_code}
                message = str(error)
            try:
                save_report(report_path, report)
            except OSError:
                print('无法保存执行报告，请检查目录写入权限。')
                return 2
    except LockError as error:
        # 不覆盖仍在运行的实例报告。
        print(str(error))
        return error.exit_code
    except OSError:
        print('无法访问配置目录或获取运行锁，请检查文件权限。')
        return 2
    print('[' + report['time'] + '] ' + message)
    print('脱敏报告：' + str(report_path))
    return report['exit_code']


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='replace')
    raise SystemExit(main())
