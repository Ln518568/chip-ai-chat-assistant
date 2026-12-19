# -*- coding: utf-8 -*-
"""本机操作：winget 装软件 / 执行一条本机命令。

安全约定：
1. 模型只给「想做什么」，真正的 argv 在本模块里重新拼装，绝不把模型文本整个丢给 shell；
2. 每次执行前必须由前端弹窗确认，确认超时一律按拒绝处理；
3. 不上传任何本机信息，输出只回给当前会话。
"""
import os
import re
import shutil
import subprocess
import threading
import time
import uuid

CONFIRM_TTL = 180          # 用户确认窗口：3 分钟
EXEC_TIMEOUT = 600         # 单条命令最长跑 10 分钟

_pending = {}              # confirm_id -> {event, decision, plan, ts}
_lock = threading.Lock()
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
# 只用于弹窗风险提示，不用于拦截：最终决定权始终在用户手上
_HIGH_RISK_RE = re.compile(
    r"(?i)(?:\bdel\b|\brmdir\b|\bformat\b|\bshutdown\b|\btaskkill\b|"
    r"\breg\s+delete\b|\bRemove-Item\b|\bStop-Process\b|\bcipher\b|"
    r"[:|]\s*(?:iex|Invoke-Expression)\b|\bwinget\s+uninstall\b|\bchoco\s+uninstall\b)"
)
# 只读/查看类命令：默认授权模式下直接放行，不必打扰用户
_LOW_RISK_RE = re.compile(
    r"(?i)^\s*(?:"
    r"dir\b|where\b|ver\b|echo\b|type\b|more\b|find\b|findstr\b|"
    r"tasklist\b|systeminfo\b|ipconfig\b|hostname\b|whoami\b|"
    r"date\b|time\b|set\b|path\b|assoc\b|ftype\b|"
    r"winget\s+(?:list|search|show|info)\b|"
    r"start\b(?!.*(?:/c|/k)\b)|"
    r"(?:python|python3|py|git|node|npm|pip|code)\s+(?:--version|-v|--help|-h)\b"
    r")"
)

MODES = ("strict", "default", "allow_all")
MODE_LABELS = {"strict": "全部控制", "default": "默认授权", "allow_all": "全部允许"}

# 权限表（供设置页文案对照）：low=只读/打开，medium=安装与一般命令，high=破坏性操作
PERMISSION_TABLE = {
    "low": "查版本、列目录、查软件、打开程序",
    "medium": "安装软件、执行一般命令",
    "high": "删除、格式化、卸载、改注册表、结束进程",
}


def need_confirm(plan, mode):
    """按授权模式判断这次操作要不要弹确认框。

    strict   = 全部控制：任何本机操作都问
    default  = 默认授权：低风险免问，其余要问
    allow_all= 全部允许：低/中风险免问；高风险仍要问（最后一道防线）
    """
    if mode not in MODES:
        mode = "default"
    risk = plan.get("risk") or "medium"
    if mode == "strict":
        return True
    if mode == "allow_all":
        return risk == "high"
    return risk != "low"


def _log(msg):
    try:
        from . import blog
        blog.log("本机操作：" + str(msg))
    except Exception:
        pass


def winget_ok():
    """winget 是 WindowsApps 里的别名，shutil.which 能找到。"""
    return shutil.which("winget") is not None


def _run(argv, timeout):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        p = subprocess.run(argv, capture_output=True, timeout=timeout,
                           encoding="utf-8", errors="replace", creationflags=flags)
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired:
        return -1, "", "执行超过 %d 秒，已结束。" % timeout
    except FileNotFoundError:
        return -1, "", "找不到可执行文件：%s" % argv[0]
    except Exception as e:
        return -1, "", str(e)


def _tidy(text, limit=4000):
    """winget 进度条用 \\r 反复刷新，只保留每段最后的状态；过长时留尾部。"""
    out = []
    for line in str(text or "").splitlines():
        line = _ANSI_RE.sub("", line)
        if "\r" in line:
            line = line.rsplit("\r", 1)[-1]
        line = line.rstrip()
        if line:
            out.append(line)
    s = "\n".join(out)
    return s[-limit:] if len(s) > limit else s


def search(query, limit=8):
    """只读查询 winget 源，返回 [{name, id, version}]，不安装任何东西。"""
    if not winget_ok():
        raise RuntimeError("这台电脑没有 winget，无法按名称查找软件。")
    q = str(query or "").strip()[:120]
    if not q:
        return []
    rc, out, err = _run(["winget", "search", "--query", q, "--source", "winget",
                         "--accept-source-agreements"], 60)
    text = _tidy(out or err, 12000)
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if re.match(r"^\s*Name\s+Id\b", ln):
            start = i + 1
            break
    items = []
    if start is not None:
        for ln in lines[start:]:
            s = ln.strip()
            if not s or set(s) <= set("- "):
                continue
            cols = re.split(r"\s{2,}", s)
            if len(cols) < 2:
                continue
            name, ident = cols[0].strip(), cols[1].strip()
            if not _ID_RE.match(ident):
                continue
            items.append({"name": name, "id": ident,
                          "version": cols[2].strip() if len(cols) > 2 else ""})
            if len(items) >= limit:
                break
    if not items and rc != 0:
        raise RuntimeError(_tidy(err, 300) or "winget 查询失败（返回码 %s）" % rc)
    return items


def _pick(candidates, query):
    q = str(query or "").strip().lower()
    if not q:
        return candidates[0]
    for c in candidates:
        if c["name"].lower() == q or c["id"].lower().endswith("." + q):
            return c
    for c in candidates:
        if q in c["name"].lower():
            return c
    return candidates[0]


def plan_install(query, ident=None):
    """生成安装计划。ident 是 winget 包 ID；没给就先搜索再选最贴近的一个。"""
    if not winget_ok():
        raise RuntimeError("这台电脑没有 winget，装不了软件。请改用官网安装包。")
    q = str(query or "").strip()[:120]
    ident = str(ident or "").strip()
    candidates = []
    if _ID_RE.match(ident):
        chosen, label = ident, ident
    else:
        if not q:
            raise RuntimeError("请说明要装什么软件。")
        candidates = search(q)
        if not candidates:
            raise RuntimeError("winget 里没找到「%s」，换个名字或给出包 ID 再试。" % q)
        best = _pick(candidates, q)
        chosen, label = best["id"], best["name"]
    argv = ["winget", "install", "--id", chosen, "--exact",
            "--accept-package-agreements", "--accept-source-agreements"]
    preview = " ".join(argv)
    tip = ("将用 winget 安装：%s\n包 ID：%s" % (label, chosen))
    if len(candidates) > 1:
        others = "、".join("%s (%s)" % (c["name"], c["id"]) for c in candidates[1:4])
        tip += "\n其他候选：" + others
    return {"kind": "install", "argv": argv, "preview": preview,
            "title": "安装软件：" + label, "reason": tip, "risk": "medium"}


def plan_command(command):
    """生成命令执行计划。cmd.exe /c 让常见 Windows 语法可用，但仍不走 shell=True。"""
    cmd = str(command or "").strip()
    if not cmd:
        raise RuntimeError("命令内容为空。")
    if "\x00" in cmd:
        raise RuntimeError("命令里含有非法字符。")
    if len(cmd) > 2000:
        raise RuntimeError("命令太长（上限 2000 字符）。")
    argv = ["cmd.exe", "/c", cmd] if os.name == "nt" else ["sh", "-c", cmd]
    # 重定向/管道/命令链会让「echo 这类只读命令」具备写文件能力，一律不按只读放行
    chained = bool(re.search(r"[|>]|&&|\|\||&", cmd))
    if _HIGH_RISK_RE.search(cmd):
        risk = "high"
    elif chained:
        risk = "medium"
    elif _LOW_RISK_RE.search(cmd):
        risk = "low"
    else:
        risk = "medium"
    return {"kind": "command", "argv": argv, "preview": cmd,
            "title": "执行本机命令",
            "reason": "AI 请求在这台电脑上运行下面这条命令。",
            "risk": risk}


def request(plan):
    """登记待确认项，返回 confirm_id。前端确认后凭 id 放行。"""
    cid = uuid.uuid4().hex
    with _lock:
        _pending[cid] = {"event": threading.Event(), "decision": None,
                         "plan": plan, "ts": time.time()}
    _log("等待用户确认：" + plan.get("preview", "")[:120])
    return cid


def resolve(cid, approved, edited=None):
    with _lock:
        item = _pending.get(str(cid or ""))
        if not item:
            return False
        plan = dict(item["plan"])
        if approved and edited and plan.get("kind") == "command":
            new = str(edited).strip()
            if new and "\x00" not in new and len(new) <= 2000:
                plan["argv"] = (["cmd.exe", "/c", new] if os.name == "nt"
                                else ["sh", "-c", new])
                plan["preview"] = new
                plan["risk"] = "high" if _HIGH_RISK_RE.search(new) else "medium"
        item["decision"] = {"approved": bool(approved), "plan": plan}
        item["event"].set()
    _log("用户已%s" % ("允许" if approved else "拒绝"))
    return True


def deny_all(reason="操作已取消"):
    """停止生成 / 关窗时把挂着的操作全部按拒绝放行，不让线程干等。"""
    with _lock:
        for item in _pending.values():
            if item["decision"] is None:
                item["decision"] = {"approved": False, "plan": item["plan"],
                                    "note": reason}
                item["event"].set()


def wait(cid, timeout=CONFIRM_TTL):
    """返回 (是否允许, plan, 拒绝/超时原因)。无论哪种结果都会清掉登记项。"""
    cid = str(cid or "")
    with _lock:
        item = _pending.get(cid)
    if not item:
        return False, None, "确认编号已失效，请重试。"
    ok = item["event"].wait(timeout)
    with _lock:
        item = _pending.pop(cid, None)
    if not ok or item is None or not item.get("decision"):
        return False, None, "等待确认超时（%d 秒），已取消，没有执行任何操作。" % timeout
    d = item["decision"]
    if not d.get("approved"):
        return False, None, d.get("note") or "你拒绝了这次操作，没有执行。"
    return True, d["plan"], ""


def execute(plan):
    """真正执行已经确认过的计划，返回给模型/用户看的回执。"""
    argv = plan["argv"]
    rc, out, err = _run(argv, EXEC_TIMEOUT)
    parts = ["已执行命令：" + plan.get("preview", "")]
    if rc == 0:
        parts.append("执行成功（返回码 0）。")
    else:
        parts.append("返回码 %d（非 0 通常表示失败或需要管理员权限）。" % rc)
    body = _tidy(out)
    if not body and rc != 0:
        body = _tidy(err)
    if body:
        parts.append("命令输出：\n" + body)
    _log("执行完毕 rc=%s：%s" % (rc, plan.get("preview", "")[:80]))
    return "\n".join(parts)
