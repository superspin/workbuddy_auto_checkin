#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wb_auto.py —— 云端 runner 执行的每日自动化：签到 + 派猫猫旅行，结果推送到飞书或爱语飞飞。

推送渠道由 WB_PUSH_PROVIDER 选择（默认 feishu）：
  - feishu：飞书自定义机器人卡片，凭证 FEISHU_WEBHOOK；
  - iyuu：爱语飞飞（iYUU）微信公众号文本消息，凭证 IYUU_TOKEN。

支持多账号（本 fork 的扩展）：
  - 凭证优先取 WB_ACCOUNTS_JSON（JSON 数组，每项 {name, token[, webhook]}），
    每个账号依次签到、派猫猫，互不影响；
  - 未配置 WB_ACCOUNTS_JSON 时回退单账号 WB_ACCESS_TOKEN，兼容旧 Secret；
  - 飞书：同一 webhook 下的账号合并成一张卡片；账号自带 webhook 时可分组推不同群；
  - 爱语飞飞：全部账号合并成一条消息（标题 + 正文），无需 webhook。

设计要点：
  1. 一次运行把签到与派猫都做掉；
  2. 先领已到家的旅行积分，再判断能否派新一趟；今日名额已用则不派；
  3. 签到与猫猫状态分开汇报；
  4. 猫猫失败不污染签到结论 —— 单账号以签定成败，整体以「全部账号签到成功」为准。

凭证来自 GitHub Secret（由本机 refresh_token.py / wb_accounts.py 注入），只读环境变量，不落盘、不打日志。
"""

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_ENDPOINT = "https://copilot.tencent.com"
IYUU_SEND_URL = "https://iyuu.cn/%s.send"
REQUEST_TIMEOUT = 20
MAX_RETRY = 3

CODE_NO_NETWORK = -1

# 日志详细程度。默认 quiet：只输出状态（HTTP 码 + 成败），不打印响应体。
# 原因：这个仓库是公开的，Actions 日志任何人可见，而响应体里有积分、连签天数、
# 旅行目的地等个人明细。要排错时在本地设 WB_LOG_LEVEL=detail 打开完整输出。
LOG_DETAIL = (os.environ.get("WB_LOG_LEVEL") or "").strip().lower() in ("detail", "debug", "verbose")


def log(msg):
    print(msg, flush=True)


def log_http(tag, code, body=None, ok=None):
    """接口调用的状态行。

    quiet 模式下只输出「标签 + HTTP 码 + 成败」，失败时附一句服务端原因
    （msg/code 字段，只有错误信息，没有个人数据）；detail 模式才打印完整响应体。
    """
    if LOG_DETAIL:
        detail = "" if body is None else " " + json.dumps(masked(body), ensure_ascii=False)
        log("  [%s] HTTP %s%s" % (tag, code, detail))
        return
    if ok is None:
        ok = isinstance(code, int) and 200 <= code < 300
    if ok:
        log("  [%s] ok（HTTP %s）" % (tag, code))
        return
    reason = ""
    if isinstance(body, dict):
        raw = body.get("msg") or body.get("message") or body.get("code")
        if raw is not None:
            reason = "：" + str(raw)[:60]
    log("  [%s] fail（HTTP %s）%s" % (tag, code, reason))


# 状态码 → 对外可说的短语。公开日志里只说发生了什么，不说具体数字。
CHECKIN_TEXT = {
    "CLAIMED": "已领取今日签到",
    "ALREADY": "今日已签过",
    "INACTIVE": "签到活动未开启",
    "NETWORK": "网络不可达",
    "AUTH": "认证被拒，需续期 token",
    "ERROR": "接口异常",
    "UNKNOWN": "未识别的返回",
}

BUDDY_TEXT = {
    "DEPARTED": "已派出新一趟",
    "IN_TRIP": "旅行中，待回家领礼物",
    "LIMIT_REACHED": "今日名额已用完",
    "NETWORK": "网络不可达",
    "AUTH": "认证被拒，需续期 token",
    "NO_BUDDY": "未激活猫猫，需先在客户端进一次活动页",
    "ERROR": "处理异常",
    "UNKNOWN_STATE": "未识别的旅行状态",
}


def brief(item, table):
    """把结论压成状态短语；遇到未知状态码原样返回，不做臆测。"""
    code = (item or {}).get("result") or "UNKNOWN"
    return table.get(code, code)


def masked(text):
    """把返回体里的 token 类字段脱敏后再落日志。"""
    if isinstance(text, dict):
        out = {}
        for k, v in text.items():
            if isinstance(v, (dict, list)):
                out[k] = masked(v)
            elif isinstance(v, str) and len(v) > 24:
                out[k] = v[:6] + "***" + v[-4:]
            else:
                out[k] = v
        return out
    if isinstance(text, list):
        return [masked(x) for x in text]
    if isinstance(text, str) and len(text) > 200:
        return text[:200] + "..."
    return text


def dig(obj, *keys):
    """逐层取值，任一层缺失返回 None。"""
    for k in keys:
        if isinstance(obj, dict) and k in obj:
            obj = obj[k]
        else:
            return None
    return obj


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def request(url, headers, method="GET", payload=None, retry=True):
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    ctx = ssl.create_default_context()
    attempt = 0
    while True:
        attempt += 1
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT, context=ctx) as resp:
                raw = resp.read().decode("utf-8", "replace")
                try:
                    return resp.status, json.loads(raw)
                except ValueError:
                    return resp.status, {"raw": raw[:300]}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                body = json.loads(raw)
            except ValueError:
                body = {"raw": raw[:300]}
            # 偶发 3xx（快速轮询时网关会短暂跳转）不是业务结论，退避后重试
            if 300 <= e.code < 400 and attempt < MAX_RETRY:
                log("  · 收到 %d 跳转，%.1fs 后重试（%d/%d）"
                    % (e.code, 2.0 * attempt, attempt, MAX_RETRY))
                import time
                time.sleep(2.0 * attempt)
                continue
            return e.code, body
        except Exception as e:
            # 只对网络抖动与 5xx 重试；写操作靠接口幂等，最多重试一次
            if not retry or attempt >= MAX_RETRY:
                return CODE_NO_NETWORK, {"error": "%s: %s" % (type(e).__name__, e)}
            log("  · 请求异常，%.1fs 后重试（%d/%d）" % (2.0, attempt, MAX_RETRY))
            import time
            time.sleep(2.0)


def get(url, headers):
    return request(url, headers, method="GET")


def post(url, headers, payload=None):
    return request(url, headers, method="POST", payload=payload)


def api_ok(code, body):
    return 200 <= code < 300 and (not isinstance(body, dict) or body.get("code", 0) == 0)


def unwrap(body):
    """真实返回统一是 {code,msg,data} 信封，业务字段都在 data 里。"""
    if isinstance(body, dict) and isinstance(body.get("data"), dict):
        return body["data"]
    return body if isinstance(body, dict) else {}


# ---------------------------------------------------------------- 签到

def run_checkin(headers, endpoint):
    """查状态 → 未签才领。返回 (ok, 汇报 dict)。"""
    scode, sbody = post(endpoint + "/v2/billing/meter/checkin-activity-status", headers)
    log_http("签到-状态", scode, sbody, api_ok(scode, sbody))

    if scode == CODE_NO_NETWORK:
        return False, {"result": "NETWORK", "report": "网络不可达，签到未完成"}
    if scode in (401, 403):
        return False, {"result": "AUTH", "report": "认证被拒（HTTP %s），请重新运行 refresh_token.py 注入新 token" % scode}
    if not (200 <= scode < 300):
        return False, {"result": "ERROR", "report": "状态接口异常（HTTP %s）" % scode}

    status = unwrap(sbody)
    if dig(status, "active") is False:
        name = dig(status, "activity_name")
        return True, {"result": "INACTIVE", "report": "签到活动未开启" + ("（%s）" % name if name else "")}

    if dig(status, "today_checked_in") in (True, 1):
        return True, {"result": "ALREADY", "report": _fmt_already(status)}

    ccode, cbody = post(endpoint + "/v2/billing/meter/daily-checkin", headers)
    log_http("签到-领取", ccode, cbody, api_ok(ccode, cbody))

    if ccode == CODE_NO_NETWORK:
        return False, {"result": "NETWORK", "report": "领取请求未送达，签到未完成"}
    if ccode in (401, 403):
        return False, {"result": "AUTH", "report": "认证被拒（HTTP %s）" % ccode}

    if _already_checked_in(ccode, cbody):
        _, fresh = post(endpoint + "/v2/billing/meter/checkin-activity-status", headers)
        return True, {"result": "ALREADY",
                      "report": _fmt_already(unwrap(fresh), via="今日已签过（服务端判定已领取）")}

    credit = dig(unwrap(cbody), "credit")
    if credit is not None:
        _, fresh = post(endpoint + "/v2/billing/meter/checkin-activity-status", headers)
        s = unwrap(fresh)
        bonus = "，且为连签奖励日" if dig(s, "is_streak_day") else ""
        streak = dig(s, "streak_days")
        cum = dig(s, "total_credits")
        tail = ""
        if streak is not None:
            tail = "（连续 %s 天%s）" % (streak, "，累计 %s 积分" % cum if cum is not None else "")
        return True, {"result": "CLAIMED", "credit": credit,
                      "report": "成功领取 %s 积分%s%s" % (credit, bonus, tail)}

    if isinstance(cbody, dict) and ("code" in cbody or "msg" in cbody):
        return False, {"result": "ERROR",
                       "report": "领取失败：%s（HTTP %s）" % (cbody.get("msg") or cbody.get("code"), ccode)}
    return False, {"result": "UNKNOWN", "report": "未识别的领取返回"}


def _already_checked_in(code, body):
    if isinstance(body, dict):
        msg = body.get("msg") or ""
        if body.get("code") == 10001 or "已签" in msg:
            return True
    return False


def _fmt_eta(arrive_at, server_now):
    """把秒级时间戳差格式化成人类可读文案；数据缺失时不编造。"""
    if arrive_at is None or server_now is None:
        return ""
    try:
        left = int(arrive_at) - int(server_now)
    except (TypeError, ValueError):
        return ""
    if left <= 0:
        return "，已到家待领"
    if left < 3600:
        return "，约 %d 分钟后到家" % max(1, left // 60)
    return "，约 %.1f 小时后到家" % (left / 3600)


def _fmt_already(status, via="今日已签过"):
    parts = []
    if dig(status, "today_credit") is not None:
        parts.append("今日 +%s" % dig(status, "today_credit"))
    if dig(status, "streak_days") is not None:
        parts.append("连续 %s 天" % dig(status, "streak_days"))
    if dig(status, "total_credits") is not None:
        parts.append("累计 %s 积分" % dig(status, "total_credits"))
    return "%s（%s）" % (via, "，".join(parts)) if parts else via


# ---------------------------------------------------------------- 猫猫

def run_buddy(headers, endpoint):
    """先领已到家的旅行积分，再判断能否派新一趟。猫猫失败不影响签到结论。"""
    base = endpoint + "/v2/activity/growth"
    notes = []
    try:
        scode, sbody = get(base + "/buddy/travel/status", headers)
        log_http("猫猫-状态", scode, sbody, api_ok(scode, sbody))

        if scode == CODE_NO_NETWORK:
            return {"result": "NETWORK", "report": "网络不可达，猫猫未处理", "notes": notes}
        if scode in (401, 403):
            return {"result": "AUTH", "report": "猫猫认证被拒（HTTP %s）" % scode, "notes": notes}
        if not (200 <= scode < 300):
            return {"result": "ERROR", "report": "旅行状态接口异常（HTTP %s）" % scode, "notes": notes}

        raw_state = dig(unwrap(sbody), "state")
        travel = raw_state
        daily_limit = bool(dig(unwrap(sbody), "daily_limit_reached"))
        travel_body = unwrap(sbody)

        # 1) 已到家 → 先领积分
        if travel == "arrived":
            ccode, cbody = post(base + "/buddy/travel/claim", headers,
                                {"record_id": dig(travel_body, "record_id")})
            log_http("猫猫-领礼物", ccode, cbody, api_ok(ccode, cbody))
            got = dig(unwrap(cbody), "reward_credit")
            if api_ok(ccode, cbody) and got is not None:
                notes.append("领旅行礼物 +%s 积分" % got)
                travel = "idle"
            else:
                return {"result": "ERROR",
                        "report": "领旅行礼物失败：%s（HTTP %s）" % (dig(cbody, "msg") or "未知", ccode),
                        "notes": notes}
        elif travel == "traveling":
            loc = dig(travel_body, "location", "name") or "?"
            notes.append("旅行中（%s%s）" % (loc, _fmt_eta(dig(travel_body, "arrive_at"),
                                                          dig(travel_body, "server_now"))))

        # 2) 判断能否派新一趟
        if travel == "traveling":
            return {"result": "IN_TRIP", "notes": notes,
                    "report": "；".join(notes) if notes else "猫猫在旅行中，无需派出"}

        if travel == "idle":
            if daily_limit:
                return {"result": "LIMIT_REACHED",
                        "report": "；".join(notes + ["今日旅行名额已用完，不再派出"])}
            kcode, kbody = get(base + "/buddy/travel/config", headers)
            log_http("猫猫-目的地", kcode, kbody, api_ok(kcode, kbody))
            locs = dig(unwrap(kbody), "locations") if 200 <= kcode < 300 else None
            if not locs or not isinstance(locs[0], dict):
                return {"result": "ERROR", "report": "未取到可派目的地", "notes": notes}
            loc = locs[0]
            dcode, dbody = post(base + "/buddy/travel/depart", headers,
                                {"location_id": loc.get("id")})
            log_http("猫猫-派出", dcode, dbody, api_ok(dcode, dbody))
            if 200 <= dcode < 300:
                depart = unwrap(dbody)
                name = dig(depart, "location", "name") or loc.get("name") or "?"
                dur = dig(depart, "duration_hours") or dig(depart, "location", "duration_hours")
                notes.append("已派猫猫去%s%s" % (name, "（约 %s 小时后回）" % dur if dur else ""))
                return {"result": "DEPARTED", "notes": notes, "report": "；".join(notes)}
            msg = dig(unwrap(dbody), "msg") or dig(dbody, "msg") or ""
            # 名额已用完属于正常幂等结果，不算失败
            if "limit" in str(msg).lower() or dcode == 429:
                notes.append("今日旅行名额已用完，不再派出")
                return {"result": "LIMIT_REACHED", "notes": notes, "report": "；".join(notes)}
            # 该账号还没领养/激活猫猫（buddy/info 返回 null）：属于首次使用前置条件，
            # 不是自动化故障，去客户端「Buddy 加油站」活动页看一眼即可激活。
            if "no active buddy" in str(msg).lower():
                return {"result": "NO_BUDDY", "notes": notes,
                        "report": "这个账号还没激活猫猫，先在客户端进一次「Buddy 加油站」活动页"}
            return {"result": "ERROR",
                    "report": "派出失败：%s（HTTP %s）" % (msg or "未知", dcode), "notes": notes}

        # 兜底：state 不是已知取值。原样汇报、不做写操作，避免误派或误领。
        return {"result": "UNKNOWN_STATE",
                "report": "；".join(notes) if notes else "未识别的旅行状态：%s" % raw_state,
                "notes": notes}
    except Exception as e:
        return {"result": "ERROR", "report": "猫猫模块异常（%s: %s）" % (type(e).__name__, e), "notes": notes}


# ---------------------------------------------------------------- 飞书

def push_feishu(webhook, sections, overall_ok, show_name=None):
    """把一张卡片推到飞书自定义机器人。返回 (ok, reason)。

    sections: [{"name": 账号名, "checkin_line": ..., "buddy_line": ...}]
      同一 webhook 下的多个账号合并成一张卡片，减少消息条数。
    重试策略与业务请求、WPS 版保持一致：
      - 网络异常 / HTTP 5xx → 自动重试（最多 MAX_RETRY 次，退避），瞬时故障自愈
      - 飞书业务拒绝（19001 地址无效、机器人开启签名校验等）→ 不重试（重试无用），
        原因带改法返回，写入结果供 step summary 展示
    兜底：脚本幂等，当天 cron 有多个时段时，下一次运行会自动再推一遍当天结果。
    """
    color = "green" if overall_ok else "red"
    lines = []
    multi = len(sections) > 1
    # 多账号时即便某个 webhook 只分到一个账号，也标出账号名，免得看不出是谁
    named = multi if show_name is None else show_name
    for idx, sec in enumerate(sections):
        if idx:
            lines.append("")
        if named:
            lines.append("**%s**" % sec["name"])
        lines.append(sec["checkin_line"])
        lines.append(sec["buddy_line"])
    heading = "Buddy 加油站" + (" · %d 个账号" % len(sections) if multi else "")
    payload = {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": color,
                "title": {"tag": "plain_text",
                          "content": "%s · %s" % (heading, "成功" if overall_ok else "部分失败")},
            },
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}}],
        },
    }
    data = json.dumps(payload).encode("utf-8")
    attempt = 0
    while True:
        attempt += 1
        try:
            req = urllib.request.Request(webhook, data=data, method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15, context=ssl.create_default_context()) as resp:
                body = json.loads(resp.read().decode("utf-8", "replace"))
                log_http("飞书", resp.status, body, body.get("code") == 0)
                if body.get("code") == 0:
                    return True, ""
                return False, ("飞书返回码 %s（19001 多为地址不对；机器人若开了签名校验也会失败。"
                               "这是配置问题，重试无用：检查 Secret FEISHU_WEBHOOK，或建机器人时"
                               "不要勾选签名校验）" % body.get("code", "未知"))
        except urllib.error.HTTPError as e:
            if e.code >= 500 and attempt < MAX_RETRY:
                log("  [飞书] HTTP %s，退避后重试（%d/%d）" % (e.code, attempt, MAX_RETRY))
                time.sleep(2.0 * attempt)
                continue
            if e.code >= 500:
                return False, "重试 %d 次后仍 HTTP %s" % (MAX_RETRY, e.code)
            return False, "HTTP %s" % e.code
        except Exception as e:
            if attempt < MAX_RETRY:
                log("  [飞书] 请求异常，退避后重试（%d/%d）：%s: %s"
                    % (attempt, MAX_RETRY, type(e).__name__, e))
                time.sleep(2.0 * attempt)
                continue
            return False, "重试 %d 次后仍异常：%s: %s" % (MAX_RETRY, type(e).__name__, e)


# ---------------------------------------------------------------- 爱语飞飞
# 文档：GET/POST https://iyuu.cn/<IYUU令牌>.send，参数 text(标题) + desp(正文)；
# POST 推荐用 JSON 体（application/json; charset=UTF-8），回应
# {"errcode": 0, "errmsg": "ok"} 即成功，否则为错误（404 多为令牌不对）。

def resolve_provider():
    """读取推送渠道：WB_PUSH_PROVIDER=feishu|iyuu（缺省 feishu）。返回 (provider, warn)。"""
    raw = (os.environ.get("WB_PUSH_PROVIDER") or "").strip().lower()
    if not raw:
        return "feishu", ""
    if raw in ("feishu", "lark"):
        return "feishu", ""
    if raw in ("iyuu", "iyuu.cn", "wechat"):
        return "iyuu", ""
    return "feishu", "未知的 WB_PUSH_PROVIDER=%r，已回退为 feishu（可选 feishu / iyuu）" % raw


def push_iyuu(token, sections, overall_ok):
    """把汇总文本推到爱语飞飞（微信公众号）。返回 (ok, reason)。

    sections 与飞书推送相同；多账号按段落合并成一条纯文本消息。
    重试策略与飞书一致：网络异常 / HTTP 5xx 退避重试，业务错误不重试。
    """
    title = "Buddy 加油站 · " + ("成功" if overall_ok else "部分失败")
    multi = len(sections) > 1
    if multi:
        title += "（%d 个账号）" % len(sections)
    lines = []
    for idx, sec in enumerate(sections):
        if idx:
            lines.append("")
        if multi:
            lines.append("【%s】" % sec["name"])
        lines.append(sec["checkin_line"])
        lines.append(sec["buddy_line"])
    payload = {"text": title, "desp": "\n".join(lines)}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    url = IYUU_SEND_URL % urllib.parse.quote(token, safe="")
    attempt = 0
    while True:
        attempt += 1
        try:
            req = urllib.request.Request(url, data=data, method="POST", headers={
                "Content-Type": "application/json; charset=UTF-8",
                "Accept": "application/json",
            })
            with urllib.request.urlopen(req, timeout=15, context=ssl.create_default_context()) as resp:
                text = resp.read().decode("utf-8", "replace")
                try:
                    body = json.loads(text)
                except ValueError:
                    body = None
                ok = isinstance(body, dict) and body.get("errcode") == 0
                log_http("爱语飞飞", resp.status, body, ok)
                if ok:
                    return True, ""
                if isinstance(body, dict):
                    return False, ("爱语飞飞返回 errcode=%s errmsg=%s（errcode 404 多为令牌不对，"
                                   "检查 Secret IYUU_TOKEN 是否完整）"
                                   % (body.get("errcode"), body.get("errmsg")))
                return False, "爱语飞飞返回了无法识别的响应（HTTP %s）" % resp.status
        except urllib.error.HTTPError as e:
            if e.code >= 500 and attempt < MAX_RETRY:
                log("  [爱语飞飞] HTTP %s，退避后重试（%d/%d）" % (e.code, attempt, MAX_RETRY))
                time.sleep(2.0 * attempt)
                continue
            return False, "HTTP %s" % e.code
        except Exception as e:
            if attempt < MAX_RETRY:
                log("  [爱语飞飞] 请求异常，退避后重试（%d/%d）：%s: %s"
                    % (attempt, MAX_RETRY, type(e).__name__, e))
                time.sleep(2.0 * attempt)
                continue
            return False, "重试 %d 次后仍异常：%s: %s" % (MAX_RETRY, type(e).__name__, e)


# ---------------------------------------------------------------- 账号与主流程

def _clean_name(text):
    """账号名只用于展示与日志标签，去掉换行与竖线，避免破坏卡片与表格排版。"""
    return " ".join(str(text or "").split()).replace("|", "/")[:40]


def load_accounts():
    """读取账号列表，返回 (accounts, error)。

    优先 WB_ACCOUNTS_JSON（JSON 数组，支持多账号）：
        [{"name": "主号", "token": "eyJ..."},
         {"name": "小号", "token": "eyJ...", "webhook": "https://..."}]
    name 缺省为「账号N」；webhook 缺省用全局 FEISHU_WEBHOOK。
    未配置 WB_ACCOUNTS_JSON 时回退单账号 WB_ACCESS_TOKEN，兼容旧 Secret。
    """
    raw = (os.environ.get("WB_ACCOUNTS_JSON") or "").strip()
    if raw:
        try:
            data = json.loads(raw)
        except ValueError as e:
            return [], "WB_ACCOUNTS_JSON 不是合法 JSON：%s" % e
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            return [], 'WB_ACCOUNTS_JSON 应为账号数组，例如 [{"name":"主号","token":"..."}]'
        accounts = []
        for i, item in enumerate(data, 1):
            if not isinstance(item, dict):
                continue
            token = str(item.get("token") or "").strip()
            if not token:
                continue
            accounts.append({
                "name": _clean_name(item.get("name") or item.get("label") or "账号%d" % i),
                "token": token,
                "webhook": str(item.get("webhook") or "").strip(),
                "endpoint": str(item.get("endpoint") or "").strip(),
            })
        if not accounts:
            return [], "WB_ACCOUNTS_JSON 里没有带 token 的有效账号"
        return accounts, ""
    legacy = (os.environ.get("WB_ACCESS_TOKEN") or "").strip()
    if legacy:
        return [{"name": _clean_name(os.environ.get("WB_ACCOUNT_NAME") or "默认账号"),
                 "token": legacy, "webhook": ""}], ""
    return [], ("缺少环境变量 WB_ACCESS_TOKEN 或 WB_ACCOUNTS_JSON"
                "（请在本机运行 refresh_token.py / wb_accounts.py 注入 GitHub Secret）")


def run_account(account, label, endpoint):
    """跑一个账号：签到 + 猫猫旅行。返回带展示文案的结果 dict（推送在调用方统一做）。"""
    headers = {
        "Accept": "application/json",
        "Authorization": "Bearer %s" % account["token"],
        "Content-Type": "application/json",
        "User-Agent": "WorkBuddy",
    }
    log("=== %s ===" % label)
    log("  ── 签到 ──")
    checkin_ok, checkin = run_checkin(headers, endpoint)
    log("  结论：%s" % brief(checkin, CHECKIN_TEXT))

    # 猫猫独立 try：任何异常都不影响签到结论
    log("  ── 猫猫旅行 ──")
    try:
        buddy = run_buddy(headers, endpoint)
    except Exception as e:
        buddy = {"result": "ERROR", "report": "猫猫模块异常（%s: %s）" % (type(e).__name__, e)}
    log("  结论：%s" % brief(buddy, BUDDY_TEXT))

    return {
        "name": account["name"],
        "checkin": {"ok": checkin_ok, **checkin},
        "buddy": {k: v for k, v in buddy.items() if k != "notes"},
        "overall_ok": checkin_ok,
        "checkin_line": ("✅ " if checkin_ok else "❌ ") + checkin["report"],
        "buddy_line": ("🐱 " + buddy.get("report", "")) if buddy.get("report") else "🐱 无结论",
    }


def failed_account(name, exc_name):
    """账号级兜底结果：只报异常类型，不把可能含响应内容的异常信息写进公开日志。"""
    report = "账号处理异常（%s）" % exc_name
    return {
        "name": name,
        "checkin": {"ok": False, "result": "ERROR", "report": report},
        "buddy": {"result": "ERROR", "report": "未执行"},
        "overall_ok": False,
        "checkin_line": "❌ " + report,
        "buddy_line": "🐱 未执行",
    }


def main():
    endpoint = os.environ.get("WB_ENDPOINT") or DEFAULT_ENDPOINT
    provider, provider_warn = resolve_provider()
    if provider_warn:
        log(provider_warn)
    webhook_default = (os.environ.get("FEISHU_WEBHOOK") or "").strip()
    iyuu_token = (os.environ.get("IYUU_TOKEN") or "").strip()
    log("推送渠道：%s" % ("爱语飞飞（iYUU 微信）" if provider == "iyuu" else "飞书"))

    accounts, err = load_accounts()
    if err:
        log(err)
        return 2
    if provider == "feishu" and not webhook_default:
        log("缺少环境变量 FEISHU_WEBHOOK（本次不推送）")
    if provider == "iyuu" and not iyuu_token:
        log("缺少环境变量 IYUU_TOKEN（本次不推送）")
    log("共 %d 个账号" % len(accounts))

    results = []
    for i, acc in enumerate(accounts, 1):
        label = ("账号 %d/%d：%s" % (i, len(accounts), acc["name"])) if len(accounts) > 1 else acc["name"]
        try:
            res = run_account(acc, label, acc.get("endpoint") or endpoint)
        except Exception as e:
            log("  账号处理异常：%s" % type(e).__name__)
            res = failed_account(acc["name"], type(e).__name__)
        results.append(res)

    overall_ok = all(r["overall_ok"] for r in results)

    if provider == "iyuu":
        if not iyuu_token:
            for r in results:
                r["push"] = {"ok": None, "reason": "未配置（缺少 IYUU_TOKEN，本次不推送）"}
        else:
            sections = [{"name": r["name"],
                         "checkin_line": r["checkin_line"],
                         "buddy_line": r["buddy_line"]} for r in results]
            ok, reason = push_iyuu(iyuu_token, sections, overall_ok)
            log("爱语飞飞推送：%s" % ("成功" if ok else "失败"))
            if LOG_DETAIL and not ok:
                log("  推送原因：%s" % reason)
            for r in results:
                r["push"] = {"ok": ok, "reason": reason}
    else:
        # 按 webhook 分组推送：账号自带的 webhook 覆盖全局；同一 webhook 的账号合并成一张卡片
        groups = {}
        for i, acc in enumerate(accounts):
            groups.setdefault(acc["webhook"] or webhook_default, []).append(i)

        for webhook, idxs in groups.items():
            if not webhook:
                for i in idxs:
                    results[i]["push"] = {"ok": None, "reason": "未配置（缺少 FEISHU_WEBHOOK，本次不推送）"}
                continue
            sections = [{"name": results[i]["name"],
                         "checkin_line": results[i]["checkin_line"],
                         "buddy_line": results[i]["buddy_line"]} for i in idxs]
            group_ok = all(results[i]["overall_ok"] for i in idxs)
            ok, reason = push_feishu(webhook, sections, group_ok, show_name=len(accounts) > 1)
            log("飞书推送：%s" % ("成功" if ok else "失败"))
            if LOG_DETAIL and not ok:
                log("  推送原因：%s" % reason)
            for i in idxs:
                results[i]["push"] = {"ok": ok, "reason": reason}

    # 公开日志只留状态码；积分、连签、目的地等明细只走推送（私有通道）
    if LOG_DETAIL:
        out = {"accounts": [{k: v for k, v in r.items() if k not in ("checkin_line", "buddy_line")}
                            for r in results],
               "overall_ok": overall_ok,
               "push_provider": provider}
    else:
        out = {"accounts": [{
            "name": r["name"],
            "checkin": {"ok": r["checkin"]["ok"], "result": r["checkin"].get("result")},
            "buddy": {"result": r["buddy"].get("result")},
            "push": {"ok": r["push"].get("ok")},
            "overall_ok": r["overall_ok"],
        } for r in results], "overall_ok": overall_ok, "push_provider": provider}
    print("RESULT_JSON " + json.dumps(out, ensure_ascii=False))

    # 结果文件供 Actions 写入 step summary（公开可见），同样只放状态，不放明细
    result_file = os.environ.get("WB_RESULT_FILE")
    if result_file:
        try:
            ok_count = sum(1 for r in results if r["overall_ok"])
            with open(result_file, "w", encoding="utf-8") as f:
                f.write("| 账号 | 签到 | 猫猫旅行 | 推送 |\n| --- | --- | --- | --- |\n")
                for r in results:
                    push_ok = r["push"].get("ok")
                    push_cell = ("✅ 已推送" if push_ok
                                 else ("— 未配置" if push_ok is None else "❌ 推送失败"))
                    f.write("| %s | %s %s | %s | %s |\n" % (
                        r["name"],
                        "✅" if r["checkin"]["ok"] else "❌",
                        brief(r["checkin"], CHECKIN_TEXT),
                        brief(r["buddy"], BUDDY_TEXT),
                        push_cell))
                f.write("| **整体** | %s | | |\n" % (
                    "✅ 全部签到达成（%d/%d）" % (ok_count, len(results)) if overall_ok
                    else "❌ 部分失败（仅 %d/%d 签到达成）" % (ok_count, len(results))))
        except OSError as e:
            log("结果文件写入失败：%s" % e)

    return 0 if overall_ok else 1


if __name__ == "__main__":
    sys.exit(main())