# 多账号支持

本 fork 在原项目基础上增加了 **多 WorkBuddy 账号** 支持：一次定时运行里依次给每个账号
签到、领猫猫礼物并派出新一趟，结果合并成一张飞书卡片。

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

  | 账号 | 签到 | 猫猫旅行 | 飞书推送 |
  | --- | --- | --- | --- |
  | 主号 | ✅ 今日已签过 | 旅行中，待回家领礼物 | ✅ 已推送 |
  | 小号 | ❌ 认证被拒，需续期 token | 认证被拒，需续期 token | ✅ 已推送 |
  | **整体** | ❌ 部分失败（仅 1/2 签到达成） | | |

- 飞书卡片（私有）保留完整明细，每个账号一小段；同一 webhook 的账号合并在同一张卡片里。
- 单个账号失败（token 过期、网络异常、模块异常）不会影响其它账号；整体成功 = 全部账号签到成功。

## 本地排错

```bash
# 打印完整响应体（默认关闭，避免公开日志泄露明细）
WB_LOG_LEVEL=detail python wb_auto.py

# 不上云，直接用 JSON 跑一遍（不配 FEISHU_WEBHOOK 则不推送）
WB_ACCOUNTS_JSON='[{"name":"主号","token":"..."}]' python wb_auto.py
```
