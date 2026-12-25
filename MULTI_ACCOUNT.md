# 多账号支持

本 fork 在原项目基础上增加了 **多 WorkBuddy 账号** 支持：一次定时运行里依次给每个账号
签到、领猫猫礼物并派出新一趟，结果合并成一条推送消息（飞书卡片或爱语飞飞微信，见下文）。

## 工作方式

凭证来自仓库 Secret `WB_ACCOUNTS_JSON`，内容是一个 JSON 数组：

```json
[
  {"name": "主号", "token": "eyJhbGciOi..."},
  {"name": "小号", "token": "eyJhbGciOi...", "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/xxxx"}
]
```

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `name` | 否 | 展示用标签（飞书卡片、Step Summary、日志里出现），缺省为「账号N」。**不要写手机号/邮箱等敏感信息**，因为仓库是公开的，日志与 Step Summary 人人可见 |
| `token` | 是 | 该账号在 WorkBuddy 客户端登录后导出的 JWT（约 28 天有效）。空 token 的条目会被跳过 |
| `webhook` | 否 | 该账号单独推送的飞书机器人地址；缺省用全局 Secret `FEISHU_WEBHOOK`。同一 webhook 的账号合并成一张卡片，不同 webhook 各推一张 |

兼容旧配置：**没有** `WB_ACCOUNTS_JSON` 时，回退到单账号的 `WB_ACCESS_TOKEN`（原项目行为）。
两者都存在时，**以 `WB_ACCOUNTS_JSON` 为准**，`WB_ACCESS_TOKEN` 会被忽略。

## 添加 / 更新账号

在仓库目录下运行 `wb_accounts.py`（Windows 上也可以双击工作区里的 `管理账号.bat` 打开菜单）：

```bash
# 1) 先在 WorkBuddy 客户端登录账号 A，然后收录为「主号」
python wb_accounts.py add 主号

# 2) 在客户端切到账号 B，收录为「小号」
python wb_accounts.py add 小号

# 3) 查看已收录账号（只显示脱敏信息与到期时间）
python wb_accounts.py list

# 4) 写入 GitHub Secret（需要 gh CLI 已登录；可用 -R 指定其它仓库）
python wb_accounts.py push
#    → gh secret set WB_ACCOUNTS_JSON -R <owner/repo>
```

其它命令：

```bash
python wb_accounts.py remove 小号   # 删除某个账号
python wb_accounts.py export        # 打印 JSON，供在 GitHub 网页手动粘贴为 Secret
```

账号清单保存在本机 `%USERPROFILE%\.wb_accounts.json`（仅本人可读，含明文 token；不会提交到仓库）。
同一个登录态重复添加会自动更新而不是产生重复条目；重新 `add` 同名账号即更新其 token。

## 续期

token 约 28 天过期（`wb_accounts.py list` 会显示剩余天数）。过期后该账号的日志会出现
`认证被拒，需续期 token`，整体状态显示部分失败，其它账号不受影响。

续期就是重新执行一遍「添加 / 更新账号」：客户端登录该账号 → `add <名字>` → `push`。

## 运行表现

- 日志（公开）只输出状态：每个账号一段 `=== 账号 1/2：主号 ===`、`ok（HTTP 200）`、
  `结论：今日已签过` 等，不含积分、连签天数、目的地。
- Step Summary（公开）是一张表：

  | 账号 | 签到 | 猫猫旅行 | 推送 |
  | --- | --- | --- | --- |
  | 主号 | ✅ 今日已签过 | 旅行中，待回家领礼物 | ✅ 已推送 |
  | 小号 | ❌ 认证被拒，需续期 token | 认证被拒，需续期 token | ✅ 已推送 |
  | **整体** | ❌ 部分失败（仅 1/2 签到达成） | | |

- 推送消息（私有）保留完整明细，每个账号一小段；飞书模式下同一 webhook 的账号合并在同一张卡片里。
- 单个账号失败（token 过期、网络异常、模块异常）不会影响其它账号；整体成功 = 全部账号签到成功。

## 推送渠道：飞书 / 爱语飞飞

用仓库变量 `WB_PUSH_PROVIDER` 选择，默认 `feishu`：

| 值 | 渠道 | 需要的凭证（Secret） | 消息形式 |
| --- | --- | --- | --- |
| `feishu` | 飞书自定义机器人 | `FEISHU_WEBHOOK` | 彩色卡片，含账号名与签到/猫猫明细 |
| `iyuu` | 爱语飞飞（iYUU 微信公众号） | `IYUU_TOKEN` | 纯文本：标题 + 各账号两三行结论 |

切换方法（任选其一）：

```bash
python wb_accounts.py provider           # 查看当前渠道
python wb_accounts.py provider iyuu      # 切到爱语飞飞（云端下次运行生效）
python wb_accounts.py provider feishu    # 切回飞书
```

- 也可以双击 `管理账号.bat` → 选 `6`。
- 或在 GitHub 仓库 `Settings → Secrets and variables → Actions → Variables` 改 `WB_PUSH_PROVIDER`。
- 或在 Actions 页手动 `Run workflow` 时在 `push_provider` 下拉里临时指定 `feishu` / `iyuu`
  （只影响这一次，不改仓库设置）。

配置爱语飞飞：

1. 到 https://iyuu.cn/ 用微信扫码关注，获取「IYUU令牌」（形如 `IYUU...`）
2. 把令牌存到工作区 `IYUU令牌.txt`（仓库目录或其上一级），或设环境变量 `IYUU_TOKEN`
3. 运行 `python wb_accounts.py push`：会同时写入 Secret `WB_ACCOUNTS_JSON` 和 `IYUU_TOKEN`
   （也可在 GitHub 网页手动把令牌加到 Secret `IYUU_TOKEN`）
4. 切换渠道后手动 Run workflow 一次，确认微信收到消息

爱语飞飞接口：`POST https://iyuu.cn/<令牌>.send`，JSON 体 `{"text": 标题, "desp": 正文}`，
返回 `{"errcode": 0, "errmsg": "ok"}` 为成功；`errcode 404` 多为令牌不对。
多账号时全部账号合并成一条消息（标题带账号数，正文用「【账号名】」分段）。
`WB_PUSH_PROVIDER=iyuu` 时账号条目里的 `webhook` 字段不生效（那是飞书专用）。
缺 `IYUU_TOKEN` 或 `FEISHU_WEBHOOK` 时只是不推送，签到/猫猫仍照常执行。

## 本地排错

```bash
# 打印完整响应体（默认关闭，避免公开日志泄露明细）
WB_LOG_LEVEL=detail python wb_auto.py

# 不上云，直接用 JSON 跑一遍（不配对应推送凭证则不推送）
WB_ACCOUNTS_JSON='[{"name":"主号","token":"..."}]' python wb_auto.py
WB_PUSH_PROVIDER=iyuu IYUU_TOKEN='IYUU...' python wb_auto.py
```

## 本机签到（WorkDaddy 多开账号，2026-12-25 起默认）

如果电脑上用 **WorkDaddy** 同时登录多个 WorkBuddy 账号，请**不要**再用 GitHub Actions
云端定时或无脑手动触发：云端只能使用之前导出的 token 快照；WorkDaddy/客户端切换账号或
刷新登录态后，旧 token 会失效，云端再拿旧 token 调接口会被服务端判定为失效会话，
可能把桌面端当前登录账号顶下线（客户端提示「登录已失效」，会话任务被打断）。

现在改为在电脑上运行以下任一方式：

- 双击工作区里的 `本地签到.bat`；
- 或双击 `管理账号.bat` → 选 `7`；
- 或命令行 `python wb_accounts.py local`。

它会：

1. 每次运行时现读 WorkDaddy 账号备份与 WorkBuddy 当前登录文件，同一账号只取
   **最新**的那份登录态；
2. 仅解密 token 用于当次请求，**不写认证文件、不刷新 token、不切换账号**；
3. 用与 WorkDaddy 自带的「循环账号静默签到」相同的方式调签到接口，最后按
   `WB_PUSH_PROVIDER`（默认 `iyuu`）推送微信；
4. 对过期/已吊销的账号直接跳过提示，不再拿失效 token 重放。

已注册 Windows 计划任务 `WorkBuddy Buddy加油站自动签到`，每天 08:17 / 14:17 / 20:17
自动执行 `本地签到.bat --scheduled`（与原来 GitHub Actions 的三个时间点一致，需要电脑开机）。

GitHub Actions 的定时已移除，并加了安全开关：仓库变量 `WB_CLOUD_ENABLED` 未设为
`true` 时，手动触发会直接提示「云端签到已停用」且不调用任何账号 token。
如果以后想重新启用云端，需要先确保各账号 token 最新，再设置该变量；仍存在被轮换顶号的风险。
