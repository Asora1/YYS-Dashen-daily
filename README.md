# 网易大神阴阳师每日签到与日、周、月礼包

Python 3.10+，Windows / Linux，全部使用标准库，无需安装 pip 依赖。每次运行分别处理福利中心每日主签到、配置会员等级的日加赠、周礼包和月礼包，默认 V4。需要自己在本机填写有效登录凭证。

支持查询后领取、领取后再次核验、已领取跳过、会话恢复和配置文件锁。日、周、月礼包按服务端周期与会员资格判断，不依赖本机日期猜测。游戏内任务、交互式账号登录和邮件通知不包含在此版本中。

## 第一次运行

1. 解压到固定目录，确认 `python --version` 为 3.10 或以上。
2. 在脚本目录打开终端，运行：

```powershell
python yys_daily.py --init
```

3. 使用文本编辑器打开新建的 `config.json`，按下一节填写；不要将真实配置上传到公开仓库或发送给他人。
4. 首先只查询：

```powershell
python yys_daily.py --check
```

5. 确认角色和等级配置无误后领取：

```powershell
python yys_daily.py --claim
```

Windows 也可双击 `check_daily.bat`（只检查）或 `claim_daily.bat`（实际领取）。默认直接运行 Python 脚本只检查，不领取。已领取的礼包会跳过，因此今天已经领过也可先验证查询。验证未领取时的实际提交，需要等到服务端下次重置。

## 从当前已登录浏览器填写配置

打开官方福利页：<https://vip.ds.163.com/portal/g/yys>。保持登录，F12 → Network → 刷新 → 选择成功的 `taskInfo` 或 `actInfo` → Headers → **Request Headers**。不需要再次导出带敏感信息的 HAR。

| JSON 字段 | 填写内容 |
|---|---|
| `cookie` | 请求头 `Cookie` 的完整值，只复制值，不带 `Cookie:` 前缀、不带外层引号 |
| `device_id` | 请求头 `GL-DeviceId` 的值 |
| `uid` | 请求头 `GL-Uid` 的值；若 Cookie 中含 `GOD_UUID` 可留空自动提取 |
| `xsrf_token` | 请求头 `GL-X-XSRF-TOKEN` 的值；若 Cookie 中含 `GL-XSRF-TOKEN` 可留空自动提取并 URL 解码 |
| `member_level` | 默认 `V4`，作用于日加赠、周礼包、月礼包；按真实会员等级填写，变化时手动修改。不能靠修改配置获得更高等级资格 |
| `activity_id` | 默认使用已抓到的活动 ID，通常无需修改 |
| `role_id` / `server` | 默认都留空，使用活动当前绑定角色；若要固定角色，两项同时填写。与网页当前绑定不一致时停止，不自动换绑 |
| `timeout` | 单次请求超时秒数，默认 20 |

字段名不区分请求头大小写。凭证值请填写成 JSON 字符串；包含双引号和反斜杠时需正确转义。若浏览器显示 `Provisional headers` 或没有 Cookie，请换一条登录后成功请求，查看原始请求头；不要复制 Response Headers 或 Set-Cookie。

发布内容不包含预填凭证。请求只发给固定官方主机 `inf-act.ds.163.com`（页面配置、活动和加赠）及 `inf.ds.163.com`（账号会话、主签到），不允许重定向或自定义主机。脚本不读取浏览器数据，也不会要求或保存密码、验证码。

## 实际流程与核验

主签到与会员礼包分别核验，不能用加赠已领取推断主签到完成。CLI 默认依次检查/领取主签到、日加赠、周礼包、月礼包：

1. 校验登录身份、阴阳师活动和绑定角色；读取官方阴阳师页面配置，核对活动 ID 和游戏代号，发现已启用的 `DAILY` 主签到礼包。
2. 向官方主签到查询接口 `get-rewardBag-infos-by-id` 请求当前角色状态，校验礼包 ID、日周期类型和布尔值 `hasApply`。已经签到则跳过；`--check` 不提交。
3. 只有 `--claim` 且 `hasApply=false` 时调用 `applyReward`，随后再次查询，必须 `hasApply=true` 才确认主签到成功。任何请求、状态或核验异常立即停止，不自动重试。
4. 再执行下述会员礼包流程。输出及报告中的 `sign_in`、`bonus`、`weekly`、`monthly` 分别记录主签到、日加赠、周礼包、月礼包状态。任一操作失败立即停止后续操作，整个执行报告错误；应先分别查询确认，不能从错误推断前面的各项均未领取。

会员日加赠、周礼包和月礼包流程：

1. 调用 `actInfo`，要求响应中确实包含登录身份和当前绑定角色，公共配置响应不会被误认为登录成功。
2. 从活动配置中分别发现“日礼包”“周礼包”“月礼包”模块，查询 `taskInfo`。任务标题和周期须匹配：日周期为 `2`、周周期为 `3`、月周期为 `7`；仅选择配置会员等级且符合资格的一项，不跨等级领取。
3. 已领取则跳过。仅在 `--claim` 模式提交。
4. 未完成调用 `doActTask`。日加赠的 HAR 中此请求直接发奖并返回 `completed=true`、`alreadyGot=true`，这种情况绝不再次领奖。即使完成/领取字段滞后，只要响应已有成功发奖或奖励记录证据，也只查询核验，不再提交第二次领取。周/月复用同一接口及保护逻辑。
5. 如果明确完成但未领取，则调用前端代码中的 `applyTaskPrize` 分支。该分支只做了离线测试，尚未在真实账号验证。
6. 再查 `taskInfo`，确认已完成、已领取才报告成功。发现发奖失败、未知状态或核验失败时停止，不盲目重复提交。

每天都会检查周/月礼包，但只在服务端确认“本周期未领取”时提交。无需额外配置周几或每月几号，周期重置以服务端为准；已领取后，后续每日运行会跳过。

校验使用 **SHA1(实际发送的 JSON 文本 + XSRF Token)**。请求体使用紧凑 UTF-8 JSON，校验和与发送内容一致。请求按当前 Cookie 中的 UID 和 XSRF Token 生成请求头和签名。所有接口均使用 POST；签到和领奖请求不会自动重试。网络超时时服务端可能已经处理，下一次运行先查询状态。

每次执行输出北京时间的简短结果，并在配置旁保存 `config.last-run.json`；自定义配置名时报告文件名也对应改变。报告不保存 Cookie、Token、账号、昵称或角色标识。以同一配置运行的实例使用系统文件锁防止重叠；锁文件残留正常，请勿在运行过程中删除锁文件。不同电脑或不同配置之间不共享锁。

运行时先调用官方 `mine/userInfo` 核验账号。仅遇到业务码 `873` 时，按官方网页流程使用现有凭证调用一次 `base/login` 恢复会话，再查账号确认 UID 与原配置一致。恢复不成功或身份变化会停止，不会提交签到或领取。

服务端更新的 Cookie 自动保存在配置旁的 `config.session.cookies`（自定义配置名对应改变），文件权限为 `600`、原子写入；它包含登录凭证，不能分享或提交到仓库。下一次运行加载该缓存。手动修改 Cookie、UID、Token 或设备 ID 后，旧缓存自动失效，不覆盖新配置。显式 UID/Token 与 Cookie 冲突时会提示配置错误，可将这两个字段留空自动提取。凭证彻底失效、会话恢复也失败时，才需要重新登录更新配置；不保证固定的免登录有效期。

## VPS 定时运行（systemd 示例）

以下命令由你在 **Linux VPS** 上执行，要求使用 systemd，且 `/usr/bin/python3` 为 Python 3.10+。无需将邮箱或凭证发给开发者。示例使用独立运行用户和 `/opt/yys-daily`；其他路径需相应修改 service 文件。

先将解压后的整个目录上传到 `/opt/yys-daily`。然后建立运行用户（仅在该用户不存在时执行）并配置权限：

```bash
sudo useradd --system --home-dir /opt/yys-daily --shell /usr/sbin/nologin yysbot
sudo chown -R yysbot:yysbot /opt/yys-daily
sudo -u yysbot /usr/bin/python3 /opt/yys-daily/yys_daily.py --init
sudo chmod 600 /opt/yys-daily/config.json
sudoedit /opt/yys-daily/config.json
```

如果你已经从 PC 上传了真实 config.json，跳过 `--init`，直接确认文件权限和填写内容；`--init` 不会覆盖已有文件。

先只查询，确认服务器接受当前凭证：

```bash
sudo -u yysbot /usr/bin/python3 /opt/yys-daily/yys_daily.py --check
```

再安装每天北京时间 00:10 执行的定时器：

```bash
sudo cp /opt/yys-daily/deploy/yys-daily.service /etc/systemd/system/
sudo cp /opt/yys-daily/deploy/yys-daily.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now yys-daily.timer
systemctl list-timers yys-daily.timer
```

`Persistent=true` 会在服务器错过执行时间后补跑。service 明确带 `--claim`，会分别处理主签到、配置等级日加赠、周礼包、月礼包。不要同时另建 cron 任务。

查看日志或手动执行一次（手动执行同样会领取）：

```bash
journalctl -u yys-daily.service -n 50 --no-pager
sudo systemctl start yys-daily.service
```

每日运行结束后 oneshot 服务处于 inactive 可能是正常情况，需看日志、退出码和最后报告；无需常驻进程。

## 退出码

| 退出码 | 含义 |
|---|---|
| 0 | 查询/领取流程正常结束，具体结果看报告：已领取、刚领取、待领取或不符合资格 |
| 2 | 配置、目录权限或报告写入错误 |
| 3 | 会话/身份校验失败或 HTTP 401/403，需要检查凭证与访问限制 |
| 4 | 网络或 HTTP 异常，无自动重试 |
| 5 | 业务错误、发奖失败、响应结构不符 |
| 6 | 操作结果不明或最终核验未通过；先在网页核对 |
| 7 | 同一配置已有实例运行 |

账号查询的业务码 `873` 会触发上述一次会话恢复；恢复仍失败，或出现 `802/805`，会作为会话校验失败报告。其他未知业务码保留数字，不会直接当作成功。无资格也属于正常查询结果，因此不能仅看退出码 0 判断奖励到账。

## 开发与测试

```bash
python -m unittest discover -s tests -v
```

测试使用人工构造的接口响应与临时配置，不会访问网易或发送邮件。覆盖签到与礼包领取、重复领取保护、会话恢复、身份与角色校验、文件锁及错误处理。定时服务需由使用者在自己的服务器安装并验证。
