#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wb_local.py —— 在本机用 WorkDaddy / WorkBuddy 最新登录态执行签到与派猫猫。

为什么需要它：
  GitHub Actions 云端执行时只能用之前复制出去的 token 快照。WorkBuddy/WorkDaddy
  会轮换登录态，旧 token 一旦过期或被轮换，云端再拿旧 token 调接口就会被服务端
  判定为失效会话，可能连带把桌面端当前登录态顶掉（客户端报「登录已失效」）。
  因此默认改为在本机执行：每次运行时现读「最新」的登录态，只读 token、不改认证
  文件、不刷新 token，用和 WorkDaddy 自带签到相同的方式直接调接口。

用法：
    python wb_local.py                 # 立即本机签到（默认走爱语飞飞推送）
    python wb_local.py --sync-only     # 只把最新登录态同步到 GitHub Secret（不本地签到、不推送）
    python wb_local.py --sync-cloud    # 先同步 Secret，再本机签到
    python wb_local.py --dry-run       # 只列出将使用的账号与到期时间，不调接口
    WB_PUSH_PROVIDER=feishu python wb_local.py   # 临时改用飞书推送

云端分工（2026-12-25 起）：
  - 本机计划任务（08:17/14:17/20:17）运行 `wb_local.py --sync-only`，只读最新登录态
    并写入仓库 Secret WB_ACCOUNTS_JSON；不刷新 token、不改登录文件。
  - GitHub Actions 定时（08:47/14:47/20:47）用该 Secret 快照签到；只拿 access token
    调业务接口，不刷新 token。电脑关机一两天时，云端继续使用最近一次同步的登录态。

登录态来源（按账号 uid 合并，取 lastRefreshTime / 文件时间最新的那一份）：
  - WorkDaddy 账号备份：%APPDATA%\\WorkDaddy\\profiles\\*\\accounts\\*.info
  - WorkBuddy 当前登录：~/.workbuddy/auth/workbuddy-desktop.info
  - 旧路径登录文件：%LOCALAPPDATA%\\CodeBuddyExtension\\Data\\Public\\auth\\workbuddy-desktop.info

不会写入、删除或刷新任何登录文件；仍然有效的已登录账号不会被退出。
"""

import glob
import json
import os
import shutil
import subprocess
import sys
import time
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import refresh_token as rt  # noqa: E402
import wb_accounts as wa   # noqa: E402

NAME_MAP_CACHE = None


def log(msg=""):
    print(msg, flush=True)


def name_map():
    """从本机已收录的账号清单里取「手机号 -> 账号名」映射（只读，不依赖 token 是否还有效）。"""
    global NAME_MAP_CACHE
    if NAME_MAP_CACHE is not None:
        return NAME_MAP_CACHE
    mapping = {}
    order = []
    for item in wa.load_accounts():
        claims = wa.decode_claims(item.get("token") or "")
        phone = str(claims.get("preferred_username") or "").strip()
        name = item.get("name") or ""
        if phone and name:
            mapping[phone] = name
            if name not in order:
                order.append(name)
    NAME_MAP_CACHE = (mapping, order)
    return NAME_MAP_CACHE


def workdaddy_account_dirs():
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~/AppData/Roaming")
    root = os.path.join(appdata, "WorkDaddy")
    dirs = []
    if os.path.isdir(os.path.join(root, "accounts")):
        dirs.append(os.path.join(root, "accounts"))
    for path in sorted(glob.glob(os.path.join(root, "profiles", "*", "accounts"))):
        if os.path.isdir(path) and path not in dirs:
            dirs.append(path)
    return dirs


def read_meta_hints():
    """WorkDaddy meta.json 里的账号昵称/脱敏手机号，仅作显示兜底。"""
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~/AppData/Roaming")
    root = os.path.join(appdata, "WorkDaddy")
    hints = {}
    metas = [os.path.join(root, "meta.json")]
    metas += sorted(glob.glob(os.path.join(root, "profiles", "*", "meta.json")))
    for meta_path in metas:
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        accounts = meta.get("accounts")
        if not isinstance(accounts, dict):
            continue
        for uid, info in accounts.items():
            if isinstance(info, dict):
                hints.setdefault(uid, {
                    "nickname": str(info.get("nickname") or ""),
                    "phone": str(info.get("phone") or ""),
                })
    return hints


def read_auth(path, source, uid_hint=""):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    auth = data.get("auth")
    if not isinstance(auth, dict):
        return None
    raw_token = auth.get("accessToken")
    if not isinstance(raw_token, (str, dict)) or not raw_token:
        return None
    account = data.get("account") if isinstance(data.get("account"), dict) else {}
    uid = account.get("uid")
    if not isinstance(uid, str) or not uid:
        uid = uid_hint
    if not uid:
        return None
    try:
        mtime_ms = int(os.path.getmtime(path) * 1000)
    except OSError:
        mtime_ms = 0
    refresh_ms = auth.get("lastRefreshTime")
    if not isinstance(refresh_ms, (int, float)):
        refresh_ms = mtime_ms
    return {
        "uid": uid,
        "path": path,
        "source": source,
        "token_raw": raw_token,
        "mtime_ms": int(mtime_ms),
        "refresh_ms": int(refresh_ms),
        "domain": str(auth.get("domain") or ""),
    }


def collect_candidates():
    """收集所有登录态文件，按 uid 选最新的那一份。"""
    candidates = []
    hints = read_meta_hints()

    for acc_dir in workdaddy_account_dirs():
        profile_dir = os.path.dirname(acc_dir)
        profile_name = os.path.basename(profile_dir)
        for path in glob.glob(os.path.join(acc_dir, "*.info")):
            uid_hint = os.path.splitext(os.path.basename(path))[0]
            label = "WorkDaddy" if profile_name == "WorkDaddy" else "WorkDaddy/%s（旧版残留）" % profile_name
            item = read_auth(path, label, uid_hint)
            if item:
                candidates.append(item)

    home = os.path.expanduser("~")
    local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    live_paths = [
        (os.path.join(home, ".workbuddy", "auth", "workbuddy-desktop.info"), "WorkBuddy 当前登录"),
        (os.path.join(local, "CodeBuddyExtension", "Data", "Public", "auth", "workbuddy-desktop.info"),
         "WorkDaddy 旧路径登录"),
    ]
    for path, source in live_paths:
        if os.path.isfile(path):
            item = read_auth(path, source)
            if item:
                candidates.append(item)

    best = {}
    for item in candidates:
        cur = best.get(item["uid"])
        if cur is None or (item["refresh_ms"], item["mtime_ms"]) > (cur["refresh_ms"], cur["mtime_ms"]):
            best[item["uid"]] = item
    return list(best.values()), hints


def decrypt_token(raw, exe):
    if isinstance(raw, str):
        return raw.strip()
    if not exe:
        raise RuntimeError("未找到 WorkBuddy 客户端，无法解密登录态")
    reply = rt.run_helper(exe, {"operation": "decrypt", "value": raw})
    return reply["accessToken"]


def endpoint_for_claims(claims):
    iss = str(claims.get("iss") or "")
    host = (urlparse(iss).hostname or "").lower()
    if host.endswith("workbuddy.cn"):
        return "https://www.workbuddy.cn"
    if host.endswith("codebuddy.cn"):
        return "https://www.codebuddy.cn"
    if host.endswith("workbuddy.ai"):
        return "https://www.workbuddy.ai"
    if host.endswith("codebuddy.ai"):
        return "https://www.codebuddy.ai"
    return ""


def resolve_accounts(dry_run=False):
    """返回 (accounts, skipped, details)。detail 只含脱敏信息，不打印/不落盘 token。"""
    phone_to_name, name_order = name_map()
    hints = read_meta_hints()
    candidates, _ = collect_candidates()
    exe = wa.find_client_exe()
    now = time.time()
    resolved = []
    skipped = []

    for item in candidates:
        uid = item["uid"]
        try:
            token = decrypt_token(item["token_raw"], exe)
        except BaseException as e:  # SystemExit 也可能来自 helper
            skipped.append({"uid": uid, "reason": "登录态解密失败（%s）" % type(e).__name__})
            continue
        claims = wa.decode_claims(token)
        phone = str(claims.get("preferred_username") or "").strip()
        exp = claims.get("exp")
        name = phone_to_name.get(phone, "")
        if not name:
            hint = hints.get(uid) or {}
            name = hint.get("nickname") or hint.get("phone") or ("账号" + (phone[-4:] if phone else uid[:8]))
        detail = {
            "name": name,
            "uid": uid,
            "phone": phone,
            "masked": wa.mask_user(claims),
            "exp": exp,
            "exp_text": wa.fmt_exp(exp),
            "source": item["source"],
            "refresh_ms": item["refresh_ms"],
            "token": token,
            "endpoint": endpoint_for_claims(claims),
        }
        try:
            if exp is not None and float(exp) <= now + 30:
                skipped.append(detail | {"reason": "token 已过期，请先在 WorkDaddy/客户端重新登录该账号"})
                continue
        except (TypeError, ValueError):
            pass
        if uid and str(claims.get("sub") or "") not in ("", uid):
            skipped.append(detail | {"reason": "token 与账号 uid 不匹配，已跳过"})
            continue
        resolved.append(detail)

    def sort_key(d):
        name = d["name"]
        if name in name_order:
            return (0, name_order.index(name), d["phone"])
        return (1, 0, d["phone"] or d["uid"])

    resolved.sort(key=sort_key)
    return resolved, skipped


def find_gh():
    """定位 gh CLI（计划任务的 PATH 可能不包含它）。"""
    candidates = [
        shutil.which("gh"),
        r"C://Program Files//GitHub CLI//gh.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\GitHub CLI\gh.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return ""


def sync_cloud(resolved):
    """把最新登录态快照写入 GitHub Secret WB_ACCOUNTS_JSON。只发送，不打印 token。"""
    repo = os.environ.get("WB_GH_REPO") or wa.DEFAULT_REPO
    payload = []
    for d in resolved:
        entry = {"name": d["name"], "token": d["token"]}
        if d.get("endpoint"):
            entry["endpoint"] = d["endpoint"]
        payload.append(entry)
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    gh = find_gh()
    if not gh:
        log("未找到 gh CLI，无法同步登录态到 GitHub。")
        return False
    proc = subprocess.run(
        [gh, "secret", "set", "WB_ACCOUNTS_JSON", "-R", repo],
        input=body.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", "replace").strip()
        log("同步登录态到 GitHub 失败：%s" % (err or "gh 返回非零，请检查 gh auth status"))
        return False
    log("已同步 %d 个账号的登录态到 GitHub Secret WB_ACCOUNTS_JSON（%s）"
        % (len(resolved), repo))
    return True


def main(argv):
    dry_run = "--dry-run" in argv or "-n" in argv
    sync_only = "--sync-only" in argv
    sync_cloud_enabled = sync_only or "--sync-cloud" in argv
    log("读取本机 WorkDaddy / WorkBuddy 最新登录态（只读，不改登录文件）……")
    resolved, skipped = resolve_accounts(dry_run=dry_run)
    if skipped:
        log("已跳过 %d 个不可用登录态：" % len(skipped))
        for item in skipped:
            log("  - %s（%s）：%s" % (item.get("name") or item.get("uid", "?")[:8],
                                    item.get("masked", "?"), item.get("reason", "不可用")))
    if not resolved:
        log("没有可用登录态，请先在 WorkDaddy / WorkBuddy 客户端登录并确认账号有效。")
        return 1

    log("可用账号 %d 个：" % len(resolved))
    for d in resolved:
        log("  - %s（%s）来源：%s，到期 %s" % (d["name"], d["masked"], d["source"], d["exp_text"]))
    if dry_run:
        if sync_cloud_enabled:
            log("dry-run：跳过同步 GitHub Secret。")
        log("dry-run：未调用签到接口。")
        return 0

    if sync_cloud_enabled:
        if not sync_cloud(resolved):
            return 1
        if sync_only:
            log("仅同步模式：本次不在本机签到，等待云端定时任务执行。")
            return 0

    payload = []
    for d in resolved:
        entry = {"name": d["name"], "token": d["token"]}
        if d.get("endpoint"):
            entry["endpoint"] = d["endpoint"]
        payload.append(entry)

    env = dict(os.environ)
    env.pop("WB_ACCESS_TOKEN", None)
    env["WB_ACCOUNTS_JSON"] = json.dumps(payload, ensure_ascii=False)
    if not (env.get("WB_PUSH_PROVIDER") or "").strip():
        env["WB_PUSH_PROVIDER"] = "iyuu"
    if not (env.get("IYUU_TOKEN") or "").strip():
        iyuu_token, iyuu_src = wa.find_iyuu_token()
        if iyuu_token:
            env["IYUU_TOKEN"] = iyuu_token
            log("爱语飞飞令牌来源：%s" % iyuu_src)
    # 防止干扰子进程的详细日志默认值（本机可自行设置 WB_LOG_LEVEL=detail）
    script = os.path.join(HERE, "wb_auto.py")
    proc = subprocess.run([sys.executable, script], cwd=HERE, env=env)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
