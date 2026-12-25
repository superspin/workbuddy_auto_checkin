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

## 本机同步登录态 + 云端签到（2026-12-25 起）

电脑上用 **WorkDaddy** 同时登录多个 WorkBuddy 账号时，采用分工方案：

1. **本机同步任务**：Windows 计划任务 `WorkBuddy Buddy加油站自动签到` 每天
   08:17 / 14:17 / 20:17 运行 `本地签到.bat --scheduled --sync-only`
   （即 `python wb_local.py --sync-only`）：
   - 现读 `%APPDATA%\WorkDaddy\accounts\*.info` 与 `~/.workbuddy/auth/workbuddy-desktop.info`，
     同一账号只取最新一份登录态，调用 WorkBuddy 自带解密组件解出 token；
   - **只读**：不写认证文件、不刷新 token、不切换账号；
   - 把可用账号与 token 快照写入仓库 Secret `WB_ACCOUNTS_JSON`（用本机 gh CLI keyring 授权）。
2. **云端签到**：GitHub Actions 每天 08:47 / 14:47 / 20:47（本地同步后 30 分钟）执行
   `wb_auto.py`，只携带 Secret 里的 access token 调签到/猫猫接口，**不刷新 token**，
   也不会改动本机登录文件；结果仍通过 iYUU（或飞书）推送。
3. **电脑关机 1～2 天**：云端继续使用最近一次同步的 token 快照签到（token 有效期约 30 天）。
   电脑开机后，下一次 08:17/14:17/20:17 的本机任务会自动把最新登录态覆盖到 Secret。
4. 若某账号在别处被重新登录/注销导致 token 失效，云端该账号会报 401 并推送失败提示；
   重新登录后等下一次本机同步即可恢复。

常用命令：

```bash
python wb_local.py --dry-run          # 只查看将使用的账号与到期时间
python wb_local.py --sync-only        # 只同步登录态到 GitHub Secret
python wb_local.py --sync-cloud       # 先同步 Secret，再本机立即签到
python wb_local.py                    # 只本机签到（不更新 Secret）
python wb_accounts.py local           # 同上，等价本机签到
```

手动本机签到仍可双击 `本地签到.bat`（不带 `--scheduled` 会暂停显示结果），或
`管理账号.bat` → 选 `7`。注意：本机同步任务依赖 gh CLI 的已登录状态（PAT 过期或被撤销时
会同步失败，需重新 `gh auth login`）。

## 每月自动保活（2026-12-25 起）

公开仓库如果连续 60 天没有仓库活动（提交等），GitHub 会自动暂停全部 `schedule`
定时工作流。仓库新增 `.github/workflows/keepalive.yml`：每月 1 日和 15 日 11:23（北京）
自动更新 `.github/keepalive.txt` 并提交一次，保持仓库活跃，避免每日签到和保活自身被暂停。
也可在 Actions 页手动运行 `仓库保活（防止定时任务被暂停）` 验证。
