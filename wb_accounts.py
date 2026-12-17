#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wb_accounts.py —— 多账号管理小工具（在本机运行）。

用途：把多个 WorkBuddy 账号的登录态收集成一个 JSON，写入仓库 Secret
WB_ACCOUNTS_JSON，云端每天就会依次给每个账号签到 + 派猫猫。

用法（在仓库目录下运行）：
    python wb_accounts.py add 主号            # 先在 WorkBuddy 客户端登录该账号，再导出
    python wb_accounts.py list                # 查看已收集账号（脱敏，含到期时间）
    python wb_accounts.py remove 主号
    python wb_accounts.py export              # 打印 JSON，供手动粘贴到 GitHub Secret
    python wb_accounts.py push [-R OWNER/REPO]  # 用 gh CLI 写入 Secret WB_ACCOUNTS_JSON
    python wb_accounts.py                     # 无参数：交互式菜单（可双击 管理账号.bat）

账号清单默认存于 %USERPROFILE%\\.wb_accounts.json（仅本机，权限仅本人；
可用环境变量 WB_ACCOUNTS_FILE 覆盖）。明文 token 只出现在该文件与 Secret 里，
不会打印到控制台，也不会进仓库。
"""

import base64
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

DEFAULT_REPO = "superspin/workbuddy_auto_checkin"
SECRET_NAME = "WB_ACCOUNTS_JSON"
TOKEN_RE = re.compile(r"----- 以下为 token -----\s*\n(\S+)\s*\n----- 以上为 token -----")


# ---------------------------------------------------------------- 本地账号清单

def accounts_file():
    return os.environ.get("WB_ACCOUNTS_FILE") or os.path.join(
        os.path.expanduser("~"), ".wb_accounts.json")


def load_accounts():
    path = accounts_file()
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        print("读取账号清单失败：%s（%s）" % (path, e))
        return []
    if isinstance(data, dict):
        data = [data]
    return [a for a in data if isinstance(a, dict) and a.get("token")]


def save_accounts(data):
    path = accounts_file()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# ---------------------------------------------------------------- 登录态解析

def decode_claims(token):
    """取 JWT 载荷（不验签，只用于本地展示账号标识与到期时间）。"""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        obj = json.loads(base64.urlsafe_b64decode(part.encode("ascii")))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def token_fingerprint(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def account_key(token):
    return decode_claims(token).get("sub") or token_fingerprint(token)


def mask_user(claims):
    u = str(claims.get("preferred_username") or "")
    if not u:
        return "未知"
    if re.fullmatch(r"\d{6,}", u):
        return u[:3] + "****" + u[-4:]
    if "@" in u:
        a, b = u.split("@", 1)
        return a[:2] + "***@" + b
    return u[:2] + "***"


def fmt_exp(exp):
    if not exp:
        return "未知（token 不是标准 JWT）"
    try:
        ts = datetime.datetime.fromtimestamp(int(exp))
    except (TypeError, ValueError, OSError):
        return "未知"
    left = ts - datetime.datetime.now()
    days = left.days
    if days < 0:
        return ts.strftime("%Y-%m-%d %H:%M") + "（已过期）"
    return ts.strftime("%Y-%m-%d %H:%M") + "（剩 %d 天）" % days


# ---------------------------------------------------------------- 导出 token

def find_client_exe():
    """定位真正的 Electron 主体 WorkBuddy-app.exe（WorkBuddy.exe 只是启动器）。"""
    env = (os.environ.get("WORKBUDDY_EXE") or "").strip()
    if env and os.path.isfile(env):
        return env
    roots = []
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            roots.append(os.path.join(base, "WorkBuddy", "versions"))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(os.path.join(local, "Programs", "WorkBuddy", "versions"))
    roots += [r"D:\Program Files\WorkBuddy\versions", r"C:\Program Files\WorkBuddy\versions"]
    best = None
    for root in roots:
        if not os.path.isdir(root):
            continue
        try:
            names = os.listdir(root)
        except OSError:
            continue
        for d in names:
            exe = os.path.join(root, d, "WorkBuddy-app.exe")
            if os.path.isfile(exe):
                m = os.path.getmtime(exe)
                if best is None or m > best[0]:
                    best = (m, exe)
    return best[1] if best else None


def export_token():
    """调用 refresh_token.py 导出当前客户端登录账号的 token（不打印明文）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    script = os.path.join(here, "refresh_token.py")
    env = dict(os.environ)
    exe = find_client_exe()
    if exe:
        env["WORKBUDDY_EXE"] = exe
    proc = subprocess.run([sys.executable, script], cwd=here, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out = proc.stdout.decode("utf-8", "replace")
    m = TOKEN_RE.search(out)
    if not m:
        err = proc.stderr.decode("utf-8", "replace")
        redacted = re.sub(r"[A-Za-z0-9._~+/-]{20,}=*", "<已脱敏>", out + err)
        print("导出失败：未能从 WorkBuddy 客户端取到登录态。")
        print("常见原因：客户端未登录 / 版本升级导致路径变化 / 客户端正在运行但未初始化完成。")
        print("诊断（已脱敏）：")
        print(redacted[-800:])
        sys.exit(1)
    return m.group(1)


# ---------------------------------------------------------------- 子命令

def cmd_add(name):
    name = (name or "").strip()
    if not name:
        try:
            name = input("给这个账号起个名字（例如 主号）：").strip()
        except (EOFError, KeyboardInterrupt):
            return 1
    if not name:
        print("名字不能为空")
        return 1
    print("正在从本机 WorkBuddy 客户端导出登录态……请确认客户端当前登录的就是「%s」。" % name)
    token = export_token()
    claims = decode_claims(token)
    key = account_key(token)

    data = load_accounts()
    hit = None
    for a in data:
        if a.get("name") == name:
            hit = a
            break
    if hit is None:
        for a in data:
            if account_key(a.get("token") or "") == key:
                hit = a
                print("这个登录态之前已收录为「%s」，现在改名为「%s」并更新 token。" % (a.get("name"), name))
                a["name"] = name
                break
    if hit is None:
        data.append({"name": name, "token": token})
    else:
        hit["token"] = token
    save_accounts(data)

    print("已保存：%s（登录账号 %s，token 到期 %s）" % (name, mask_user(claims), fmt_exp(claims.get("exp"))))
    print("当前共 %d 个账号，保存在：%s" % (len(data), accounts_file()))
    print("下一步：运行 `python wb_accounts.py push`（或菜单 4）写入 GitHub Secret。")
    return 0


def cmd_list():
    data = load_accounts()
    if not data:
        print("还没有收录任何账号。先运行：python wb_accounts.py add 主号")
        return 0
    print("共 %d 个账号（清单：%s）：" % (len(data), accounts_file()))
    for i, a in enumerate(data, 1):
        claims = decode_claims(a.get("token") or "")
        extra = "  webhook=自定义" if a.get("webhook") else ""
        print("  %d) %-10s 登录账号 %-16s 到期 %s%s" % (
            i, a.get("name", "?"), mask_user(claims), fmt_exp(claims.get("exp")), extra))
    return 0


def cmd_remove(name):
    name = (name or "").strip()
    data = load_accounts()
    kept = [a for a in data if a.get("name") != name]
    if len(kept) == len(data):
        print("没有名为「%s」的账号。当前：%s" % (name, "、".join(a.get("name", "?") for a in data) or "（空）"))
        return 1
    save_accounts(kept)
    print("已删除「%s」，剩余 %d 个账号。记得重新 push 到 GitHub。" % (name, len(kept)))
    return 0


def cmd_export():
    data = load_accounts()
    if not data:
        print("还没有收录任何账号。")
        return 1
    payload = [{"name": a.get("name", ""), "token": a.get("token", "")}
               | ({"webhook": a["webhook"]} if a.get("webhook") else {})
               for a in data]
    print("把下面整段 JSON 粘贴为 GitHub Secret `%s` 的值（含明文 token，别贴到公开地方）：" % SECRET_NAME)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_push(repo=None):
    data = load_accounts()
    if not data:
        print("还没有收录任何账号。先运行：python wb_accounts.py add 主号")
        return 1
    gh = shutil.which("gh")
    if not gh:
        print("未找到 gh CLI，无法自动写 Secret。请改用 `wb_accounts.py export` 手动粘贴到 GitHub。")
        return 1
    repo = repo or os.environ.get("WB_GH_REPO") or DEFAULT_REPO
    payload = json.dumps([{"name": a.get("name", ""), "token": a.get("token", "")}
                          | ({"webhook": a["webhook"]} if a.get("webhook") else {})
                          for a in data],
                         ensure_ascii=False, separators=(",", ":"))
    p = subprocess.run([gh, "secret", "set", SECRET_NAME, "-R", repo],
                       input=payload.encode("utf-8"),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        err = (p.stderr or b"").decode("utf-8", "replace").strip()
        print("写入失败：%s" % (err or "gh 返回非零，先确认 gh auth status 已登录"))
        return 1
    print("已写入 Secret %s（%d 个账号）→ %s" % (SECRET_NAME, len(data), repo))

    q = subprocess.run([gh, "secret", "list", "-R", repo],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out = (q.stdout or b"").decode("utf-8", "replace")
    if "WB_ACCESS_TOKEN" in out:
        print("提示：仓库里还留着旧 Secret WB_ACCESS_TOKEN。只要 %s 存在，它就会被忽略；" % SECRET_NAME)
        print("      为避免以后续期改错地方，建议删除：gh secret delete WB_ACCESS_TOKEN -R %s" % repo)
    print("下一步：在 Actions 页手动 Run workflow 一次，确认飞书卡片里出现了全部账号。")
    return 0


def interactive():
    while True:
        print()
        print("========== WorkBuddy 多账号管理 ==========")
        print("  1. 添加/更新账号（先在 WorkBuddy 客户端登录该账号）")
        print("  2. 查看已收录账号")
        print("  3. 删除账号")
        print("  4. 推送到 GitHub Secret（%s）" % SECRET_NAME)
        print("  5. 导出 JSON（手动粘贴用）")
        print("  0. 退出")
        try:
            choice = input("请选择：").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        try:
            if choice == "1":
                cmd_add(None)
            elif choice == "2":
                cmd_list()
            elif choice == "3":
                name = input("要删除的账号名：").strip()
                cmd_remove(name)
            elif choice == "4":
                cmd_push(None)
            elif choice == "5":
                cmd_export()
            elif choice == "0":
                return 0
            else:
                print("无效选项")
        except SystemExit as e:
            if e.code not in (0, None):
                print("上一步未完成，返回菜单。")


def main(argv):
    if not argv:
        return interactive()
    cmd = argv[0].lower()
    if cmd == "add":
        return cmd_add(argv[1] if len(argv) > 1 else None)
    if cmd == "list":
        return cmd_list()
    if cmd == "remove":
        if len(argv) < 2:
            print("用法：python wb_accounts.py remove 账号名")
            return 1
        return cmd_remove(argv[1])
    if cmd == "export":
        return cmd_export()
    if cmd == "push":
        repo = None
        for flag in ("-R", "--repo"):
            if flag in argv:
                i = argv.index(flag)
                repo = argv[i + 1] if i + 1 < len(argv) else None
        return cmd_push(repo)
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
