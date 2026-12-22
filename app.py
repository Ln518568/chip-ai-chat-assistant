# -*- coding: utf-8 -*-
import base64
import ctypes
import json
import os
import re
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.parse
from urllib.parse import urlparse

import requests
import webview

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import config, llm, session, skills, search, blog, market, perf, localops, sandbox

blog.install()

if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
    BUNDLE_DIR = getattr(sys, "_MEIPASS", APP_DIR)
    WEB_DIR = os.path.join(BUNDLE_DIR, "web")
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
    BUNDLE_DIR = APP_DIR
    WEB_DIR = os.path.join(APP_DIR, "web")
TMP_DIR = os.path.join(config.DATA_DIR, "tmp")
PORT = 18765
APP_NAME = "AI对话助手"
_STOP_FLAG = {"on": False}   # 停止当前生成：前端 /api/stop 置位，llm 流式循环检查
# 判断本轮是否真的在聊角色卡：用户原话可以宽松，技能正文只认强特征词
# （像 novel-writer 正文里也有“角色设定”，不能因此把写小说变成写卡）
_CARD_HINT_RE = re.compile(r"角色卡|人物卡|SillyTavern|CharCraft|chara_card", re.I)
_CARD_HINT_TEXT_RE = re.compile(r"角色卡|人物卡|角色设定|人设|开场白|世界书|SillyTavern|CharCraft|chara_card", re.I)

# 自绘标题栏：frameless 视觉 + 原生窗口行为（保留 Win+←/→ 吸附、缩放、最大化不挡任务栏）
_CHROME_HWND = None
_U32 = ctypes.WinDLL("user32") if os.name == "nt" else None   # 全局复用，避免高频 LoadLibrary
_WNDPROC_REF = None
_ORIG_WNDPROC = None
_CHROME_ERR = None
_CHROME_NO_MINMAX = False
_CHROME_NO_NCCALCSIZE = False
_NC_DRAG_MSG = 0x8101


def _post_nc(ht):
    """拖动/缩放交给系统原生处理。ReleaseCapture 只对调用线程有效，
    js_api 来自后台线程，所以投递自定义消息给 UI 线程的 WndProc 处理。"""
    try:
        hwnd = _CHROME_HWND
        if not hwnd:
            return
        u32 = _U32
        u32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        pt = POINT()
        u32.GetCursorPos(ctypes.byref(pt))
        u32.PostMessageW(hwnd, _NC_DRAG_MSG, ht, ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF))
    except Exception:
        pass


def _install_custom_chrome():
    """窗口加载后改造：去掉系统标题栏但保留原生缩放/吸附（仅 Windows）。"""
    global _CHROME_HWND, _WNDPROC_REF, _ORIG_WNDPROC, _CHROME_ERR
    try:
        if sys.platform != "win32":
            _CHROME_ERR = "not win32"
            return
        u32 = _U32
        u32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        u32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        found = []
        CB = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)

        def _enum_cb(h, _l):
            buf = ctypes.create_unicode_buffer(256)
            u32.GetWindowTextW(h, buf, 256)
            if buf.value == APP_NAME:
                pid = ctypes.c_ulong(0)
                u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                if pid.value == os.getpid():
                    found.append(h)
            return 1

        u32.EnumWindows(CB(_enum_cb), None)
        hwnd = found[0] if found else None
        if not hwnd:
            _CHROME_ERR = "hwnd not found"
            return
        GWL_STYLE = -16
        GWL_WNDPROC = -4
        WM_NCCALCSIZE = 0x83
        WM_GETMINMAXINFO = 0x24
        SWP = 0x0020 | 0x0004 | 0x0002 | 0x0001
        MONITOR_DEFAULTTONEAREST = 2
        _CHROME_HWND = hwnd

        # 窗口图标：从多尺寸 ICO 提取，设置窗口与窗口类图标（任务栏 / Alt+Tab）
        try:
            icon_path = os.path.join(BUNDLE_DIR, "web", "logo.ico")
            if not os.path.exists(icon_path):
                blog.log("窗口图标：找不到 " + icon_path)
            else:
                u32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_uint]
                u32.LoadImageW.restype = ctypes.c_void_p
                u32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
                IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
                WM_SETICON, ICON_BIG, ICON_SMALL = 0x80, 1, 0
                hicon = u32.LoadImageW(None, icon_path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE)
                if hicon:
                    u32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon)
                    u32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon)
                    blog.log("窗口图标：已设置 WM_SETICON")
                else:
                    blog.log("窗口图标：LoadImageW 失败 %s" % (ctypes.get_last_error(),))
                if ctypes.sizeof(ctypes.c_void_p) == 8:
                    scl = u32.SetClassLongPtrW
                    scl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
                    scl.restype = ctypes.c_void_p
                else:
                    scl = u32.SetClassLongW
                    scl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ulong]
                    scl.restype = ctypes.c_ulong
                if hicon:
                    scl(hwnd, -14, hicon)   # GCL_HICON
                    scl(hwnd, -34, hicon)   # GCL_HICONSM
                    blog.log("窗口图标：已设置 GCL_HICON")
        except Exception as e:
            blog.log("窗口图标异常：" + str(e))

        u32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u32.GetWindowLongW.restype = ctypes.c_long
        u32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        u32.SetWindowLongW.restype = ctypes.c_long
        u32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]

        # 64 位下 GWL_WNDPROC 必须用 *Ptr 版本
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            get_proc, set_proc = u32.GetWindowLongPtrW, u32.SetWindowLongPtrW
        else:
            get_proc, set_proc = u32.GetWindowLongW, u32.SetWindowLongW
        get_proc.argtypes = [ctypes.c_void_p, ctypes.c_int]
        get_proc.restype = ctypes.c_void_p
        set_proc.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        set_proc.restype = ctypes.c_void_p
        u32.CallWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        u32.CallWindowProcW.restype = ctypes.c_ssize_t
        u32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        u32.MonitorFromWindow.restype = ctypes.c_void_p
        u32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        u32.GetMonitorInfoW.restype = ctypes.c_int

        class MINMAXINFO(ctypes.Structure):
            _fields_ = [("ptReserved", ctypes.c_long * 2),
                        ("ptMaxSize", ctypes.c_long * 2),
                        ("ptMaxPosition", ctypes.c_long * 2),
                        ("ptMinTrackSize", ctypes.c_long * 2),
                        ("ptMaxTrackSize", ctypes.c_long * 2)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_ulong),
                        ("rcMonitor", ctypes.c_long * 4),
                        ("rcWork", ctypes.c_long * 4),
                        ("dwFlags", ctypes.c_ulong)]

        orig = get_proc(hwnd, GWL_WNDPROC)
        if not orig:
            _CHROME_ERR = "cannot read wndproc"
            return

        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)

        def _wndproc(h, msg, wp, lp):
            try:
                if msg == _NC_DRAG_MSG:
                    u32.ReleaseCapture()
                    u32.PostMessageW(h, 0xA1, wp, lp)
                    return 0
                if msg == WM_NCCALCSIZE and wp and not _CHROME_NO_NCCALCSIZE:
                    return 0
                if msg == WM_GETMINMAXINFO and not _CHROME_NO_MINMAX:
                    mmi = ctypes.cast(lp, ctypes.POINTER(MINMAXINFO)).contents
                    mon = u32.MonitorFromWindow(h, MONITOR_DEFAULTTONEAREST)
                    mi = MONITORINFO()
                    mi.cbSize = ctypes.sizeof(MONITORINFO)
                    if u32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                        mmi.ptMaxSize[0] = mi.rcWork[2] - mi.rcWork[0]
                        mmi.ptMaxSize[1] = mi.rcWork[3] - mi.rcWork[1]
                        mmi.ptMaxPosition[0] = mi.rcWork[0]
                        mmi.ptMaxPosition[1] = mi.rcWork[1]
                    return 0
                return u32.CallWindowProcW(orig, h, msg, wp, lp)
            except Exception:
                return u32.CallWindowProcW(orig, h, msg, wp, lp)

        _ORIG_WNDPROC = orig
        _WNDPROC_REF = WNDPROC(_wndproc)
        if not set_proc(hwnd, GWL_WNDPROC, ctypes.cast(_WNDPROC_REF, ctypes.c_void_p)):
            _CHROME_ERR = "set wndproc failed"
            _WNDPROC_REF = None

        style = u32.GetWindowLongW(hwnd, GWL_STYLE)
        style |= 0x00040000   # WS_THICKFRAME
        style |= 0x00020000   # WS_MINIMIZEBOX
        style |= 0x00010000   # WS_MAXIMIZEBOX
        style |= 0x00080000   # WS_SYSMENU
        style &= ~0x00C00000  # 去 WS_CAPTION
        style &= ~0x80000000  # 去 WS_POPUP
        u32.SetWindowLongW(hwnd, GWL_STYLE, style)
        u32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP)
    except Exception as e:
        _CHROME_ERR = repr(e)


# ---------- 主窗口位置/尺寸记忆（user\window.json） ----------
# settings.json 只存宽高与最大化；窗口左上角坐标、"最大化时的还原尺寸"另记在 window.json，
# 启动时优先按它恢复，并把逻辑坐标钳制在当前虚拟屏幕范围内，避免换显示器后窗口跑出屏幕。
WINMEM_FILE = "window.json"
WINMEM_MIN = (820, 560)
WINMEM_SAVE_DELAY = 0.8
_WINMEM = {"cur": None, "last": None, "timer": None, "gen": 0, "lock": threading.RLock()}


def _winmem_path():
    return os.path.join(config.DATA_DIR, WINMEM_FILE)


def _winmem_load():
    try:
        with open(_winmem_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return None


def _winmem_clamp(x, y, w, h, min_w, min_h, bounds):
    """把保存的逻辑像素矩形钳到屏幕范围内；尺寸不合法返回 None。"""
    try:
        x, y, w, h = int(x), int(y), int(w), int(h)
    except Exception:
        return None
    if w < min_w or h < min_h:
        return None
    if bounds:
        vx, vy, vw, vh = bounds
        w = max(min_w, min(w, vw))
        h = max(min_h, min(h, vh))
        x = max(vx, min(x, vx + vw - w))
        y = max(vy, min(y, vy + vh - h))
    return (x, y, w, h)


def _winmem_screen_bounds():
    """逻辑像素的虚拟屏幕范围（与 pywebview 的 x/y/w/h 单位一致）。"""
    try:
        u = ctypes.windll.user32
        try:
            dpi = int(u.GetDpiForSystem()) or 96
        except Exception:
            dpi = 96
        s = dpi / 96.0
        vx = int(round(u.GetSystemMetrics(76) / s))
        vy = int(round(u.GetSystemMetrics(77) / s))
        vw = int(round(u.GetSystemMetrics(78) / s))
        vh = int(round(u.GetSystemMetrics(79) / s))
        if vw > 0 and vh > 0:
            return (vx, vy, vw, vh)
    except Exception:
        pass
    return None


def _winmem_apply_rect(native, rect):
    """把无边框窗口的外框精确摆回保存的逻辑矩形。

    pywebview 先在带边框状态下设宽高、随后才切成无边框，实际外框会比保存值小一圈；
    窗口显示完成后按保存值再摆一次（位置 + 尺寸），避免每次启动都缩一点、偏一点。
    """
    try:
        x, y, w, h = [int(v) for v in rect]
        scale = float(getattr(native, "_scale", 1.0) or 1.0)
        hwnd = int(native.Handle.ToInt32())
        if not hwnd:
            return False
        tx, ty = int(round(x * scale)), int(round(y * scale))
        tw, th = int(round(w * scale)), int(round(h * scale))
        u = ctypes.WinDLL("user32", use_last_error=True)

        class RECT(ctypes.Structure):
            _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                        ("r", ctypes.c_long), ("b", ctypes.c_long)]

        class POINTS(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint), ("flags", ctypes.c_uint),
                        ("showCmd", ctypes.c_uint), ("ptMinPosition", POINTS),
                        ("ptMaxPosition", POINTS), ("rcNormalPosition", RECT)]

        if str(getattr(native, "WindowState", "Normal")).endswith("Maximized"):
            wp = WINDOWPLACEMENT()
            wp.length = ctypes.sizeof(WINDOWPLACEMENT)
            if not u.GetWindowPlacement(hwnd, ctypes.byref(wp)):
                return False
            wp.rcNormalPosition = RECT(tx, ty, tx + tw, ty + th)
            wp.flags |= 0x0004  # WPF_ASYNCWINDOWPLACEMENT
            wp.showCmd = 3  # SW_SHOWMAXIMIZED
            return bool(u.SetWindowPlacement(hwnd, ctypes.byref(wp)))
        return bool(u.SetWindowPos(hwnd, 0, tx, ty, tw, th, 0x0004 | 0x0010))
    except Exception as e:
        blog.log("窗口位置校正失败：" + repr(e))
        return False


def _winmem_commit(data):
    st = _WINMEM
    with st["lock"]:
        if st["cur"] == data:
            return
        try:
            path = _winmem_path()
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            st["cur"] = data
        except Exception as e:
            blog.log("保存窗口位置失败：" + str(e))


def _winmem_capture(win):
    st = _WINMEM
    try:
        native = getattr(win, "native", None)
        if native is None:
            return
        try:
            state = str(native.WindowState)
        except Exception:
            state = "Normal"
        if state.endswith("Minimized"):
            return
        if state.endswith("Maximized"):
            with st["lock"]:
                cur = dict(st["cur"] or {})
                last = dict(st["last"] or {})
            cur["max"] = True
            if not all(k in cur for k in ("x", "y", "w", "h")) and last:
                cur.update(last)
            if all(k in cur for k in ("x", "y", "w", "h")):
                _winmem_commit({"x": int(cur["x"]), "y": int(cur["y"]),
                                "w": int(cur["w"]), "h": int(cur["h"]), "max": True})
            return
        try:
            scale = float(getattr(native, "_scale", 1.0) or 1.0)
        except Exception:
            scale = 1.0
        try:
            x = int(round(native.Left / scale))
            y = int(round(native.Top / scale))
            ww = int(round(native.Width / scale))
            hh = int(round(native.Height / scale))
        except Exception:
            return
        if ww < WINMEM_MIN[0] or hh < WINMEM_MIN[1]:
            return
        with st["lock"]:
            st["last"] = {"x": x, "y": y, "w": ww, "h": hh}
        _winmem_commit({"x": x, "y": y, "w": ww, "h": hh, "max": False})
    except Exception as e:
        blog.log("记录窗口位置失败：" + repr(e))


def _winmem_fire(win, g):
    st = _WINMEM
    with st["lock"]:
        if g != st["gen"]:
            return
    _winmem_capture(win)


def _winmem_schedule(win, delay=WINMEM_SAVE_DELAY):
    """拖动/缩放时防抖保存：连续事件只在停手后落一次盘。"""
    st = _WINMEM
    try:
        with st["lock"]:
            st["gen"] += 1
            g = st["gen"]
            t0 = st["timer"]
            if t0 is not None:
                t0.cancel()
            t = threading.Timer(delay, _winmem_fire, (win, g))
            t.daemon = True
            st["timer"] = t
            t.start()
    except Exception:
        pass


def _winmem_on_closing(win):
    st = _WINMEM
    try:
        with st["lock"]:
            st["gen"] += 1
            if st["timer"] is not None:
                st["timer"].cancel()
                st["timer"] = None
        _winmem_capture(win)
    except Exception:
        pass


def _winmem_on_shown(win):
    st = _WINMEM
    try:
        with st["lock"]:
            pend = st.get("pending")
            if pend and getattr(win, "native", None) is not None:
                st["pending"] = None
                ok = _winmem_apply_rect(win.native, pend)
                blog.log("窗口位置恢复 applied=%s target=%s" % (ok, pend))
    except Exception as e:
        blog.log("窗口位置恢复失败：" + repr(e))
    _winmem_schedule(win)


def _winmem_reconcile_max(mx):
    """让 settings.json 的 win_maximized 与 window.json 保持一致（强制结束进程后可能滞后）。"""
    try:
        c = config.load()
        if bool(c.get("win_maximized")) == mx:
            return
        sp = getattr(config, "SETTINGS_PATH", "")
        if sp and os.path.isfile(sp):
            bak = sp + ".bak-winmem"
            if not os.path.exists(bak):
                with open(sp, "rb") as fr, open(bak, "wb") as fw:
                    fw.write(fr.read())
        c["win_maximized"] = mx
        config.save(c)
    except Exception as e:
        blog.log("同步窗口最大化状态失败：" + str(e))


def _winmem_plan(win_w, win_h, win_max):
    """读取 window.json 并钳制；返回 (x, y, w, h, max, 是否来自 window.json)。"""
    raw = _winmem_load()
    if raw:
        rect = _winmem_clamp(raw.get("x"), raw.get("y"), raw.get("w"), raw.get("h"),
                             WINMEM_MIN[0], WINMEM_MIN[1], _winmem_screen_bounds())
        if rect:
            return (rect[0], rect[1], rect[2], rect[3], bool(raw.get("max")), True)
    return (None, None, win_w, win_h, win_max, False)


def _winmem_attach(win, saved):
    """创建主窗口后挂事件：shown 时校正外框，拖动/缩放/最大化防抖保存，关闭时落盘。"""
    st = _WINMEM
    try:
        if saved:
            with st["lock"]:
                st["cur"] = dict(saved)
                st["last"] = {k: saved[k] for k in ("x", "y", "w", "h")}
                st["pending"] = (saved["x"], saved["y"], saved["w"], saved["h"])
        win.events.resized += lambda *a: _winmem_schedule(win)
        win.events.moved += lambda *a: _winmem_schedule(win)
        win.events.maximized += lambda *a: _winmem_schedule(win)
        win.events.restored += lambda *a: _winmem_schedule(win)
        win.events.shown += lambda *a: _winmem_on_shown(win)
        win.events.loaded += lambda *a: _winmem_schedule(win)
        win.events.closing += lambda *a: _winmem_on_closing(win)
    except Exception as e:
        blog.log("窗口位置记忆挂载失败：" + repr(e))


def _save_image(data_url):
    """把前端传来的 data:image/... 落到 data/tmp，返回写进会话的相对路径。"""
    m = re.match(r"^data:image/([A-Za-z0-9.+-]+);base64,(.+)$", str(data_url or ""), re.S)
    if not m:
        return ""
    ext = m.group(1).lower().split("+")[0]
    ext = {"jpeg": "jpg"}.get(ext, ext)
    if not re.fullmatch(r"[a-z0-9]{2,5}", ext):
        ext = "png"
    try:
        raw = base64.b64decode(m.group(2))
    except Exception:
        return ""
    if not raw:
        return ""
    os.makedirs(TMP_DIR, exist_ok=True)
    name = uuid.uuid4().hex + "." + ext
    with open(os.path.join(TMP_DIR, name), "wb") as f:
        f.write(raw)
    return "tmp/" + name


def _save_attachment_bytes(name, raw, ext=None):
    """把上传附件的原始字节落到 data/tmp，返回绝对路径（供通用文件编辑读取）。"""
    raw = bytes(raw or b"")
    if not raw:
        return ""
    ext = str(ext or os.path.splitext(str(name or ""))[1]).lstrip(".").lower()
    if not re.fullmatch(r"[a-z0-9]{1,12}", ext):
        ext = "bin"
    os.makedirs(TMP_DIR, exist_ok=True)
    path = os.path.join(TMP_DIR, uuid.uuid4().hex + "." + ext)
    with open(path, "wb") as f:
        f.write(raw)
    return path


def _load_image(path):
    """编辑/重新生成时从会话里的路径读回图片，不再让用户重新上传。"""
    name = os.path.basename(str(path or ""))
    if not re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]{2,5}", name):
        return ""
    fp = os.path.join(TMP_DIR, name)
    if not os.path.exists(fp):
        return ""
    ext = name.rsplit(".", 1)[-1]
    mime = {"jpg": "image/jpeg", "png": "image/png"}.get(ext, "image/" + ext)
    with open(fp, "rb") as f:
        return "data:%s;base64,%s" % (mime, base64.b64encode(f.read()).decode("ascii"))


def _is_public_url(u):
    """图片中转前校验：只允许公网 http(s)。域名解析后拒绝回环/内网/链路本地地址，
    避免模型输出或网页内容诱导程序访问本机服务与内网。"""
    import ipaddress
    import socket
    try:
        p = urlparse(u)
        if p.scheme not in ("http", "https"):
            return False
        host = (p.hostname or "").strip().lower()
        if not host or host == "localhost" or host.endswith(".local"):
            return False
        port = p.port or (443 if p.scheme == "https" else 80)
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        if not infos:
            return False
        for info in infos:
            ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
            if (ip.is_private or ip.is_loopback or ip.is_link_local
                    or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
                return False
        return True
    except Exception:
        return False


def _quota_snapshot(base_url=None, api_key=None):
    """用指定接口的 Key 查额度：new-api 兼容的 billing 接口（按 Key 统计）。
    不传参数时用当前配置；返回 {success, total, used, remaining, symbol, display_type}。"""
    cfg = config.load()
    base = str(base_url if base_url is not None else cfg.get("base_url") or "").strip().rstrip("/")
    key = str(api_key if api_key is not None else cfg.get("api_key") or "").strip()
    if perf.is_local({"base_url": base}):
        return {"success": False, "message": "本地接口没有计费信息"}
    if not base.startswith(("http://", "https://")) or not key:
        return {"success": False, "message": "尚未配置接口地址或密钥"}
    headers = {"Authorization": "Bearer " + key, "Accept": "application/json"}
    # DeepSeek 官方接口没有 billing 端点，但提供账户余额（只有剩余，没有已用）
    if (urlparse(base).hostname or "").lower() == "api.deepseek.com":
        try:
            r = requests.get("https://api.deepseek.com/user/balance", headers=headers, timeout=6)
            infos = (r.json() if r.status_code == 200 else {}).get("balance_infos") or []
            cur = infos[0] if infos else None
            if cur:
                currency = str(cur.get("currency") or "CNY").upper()
                return {"success": True, "total": None, "used": None,
                        "remaining": float(cur.get("total_balance") or 0),
                        "symbol": "¥" if currency == "CNY" else "$",
                        "display_type": currency,
                        "note": "DeepSeek 官方接口只提供账户余额"}
            return {"success": False, "message": "接口未返回余额"}
        except Exception as e:
            return {"success": False, "message": str(e)[:120]}
    # 站点同时提供带 /v1 与不带 /v1 的 billing 接口，两种前缀都试一次
    prefixes = [base, base[:-3].rstrip("/")] if base.lower().endswith("/v1") else [base, base + "/v1"]

    def fetch(path):
        last = ""
        for pre in prefixes:
            try:
                r = requests.get(pre + path, headers=headers, timeout=6)
            except Exception as e:
                last = str(e)[:120]
                continue
            if r.status_code != 200:
                last = "接口返回 %s" % r.status_code
                continue
            try:
                data = r.json()
            except Exception:
                last = "接口返回不是 JSON"
                continue
            err = data.get("error") if isinstance(data, dict) else None
            if err:
                if isinstance(err, dict):
                    err = err.get("message") or err.get("type")
                last = str(err)[:120]
                continue
            return data
        raise RuntimeError(last or "请求失败")

    try:
        sub = fetch("/dashboard/billing/subscription")
    except Exception as e:
        return {"success": False, "message": str(e)}
    try:
        usage = fetch("/dashboard/billing/usage")
    except Exception:
        usage = {}          # 额度接口可用但用量接口挂了：至少还能显示总额度
    try:
        total = float(sub.get("hard_limit_usd"))
    except Exception:
        total = None
    try:
        used = float(usage.get("total_usage") or 0) / 100.0   # 单位是分
    except Exception:
        used = None
    if total is None and used is None:
        return {"success": False, "message": "接口未返回额度数据"}
    remaining = max(0.0, total - used) if (total is not None and used is not None) else None

    # 站点展示币种（/api/status 公开接口），失败就按美元符号显示
    symbol, dtype = "$", "USD"
    try:
        from urllib.parse import urlsplit
        sp = urlsplit(base)
        r = requests.get(sp.scheme + "://" + sp.netloc + "/api/status", timeout=4)
        if r.status_code == 200:
            info = r.json() or {}
            info = info.get("data") if isinstance(info.get("data"), dict) else info
            dtype = str(info.get("quota_display_type") or "USD").upper()
            if dtype == "CNY":
                symbol = "¥"
            elif dtype == "TOKENS":
                symbol = ""
            elif dtype == "CUSTOM":
                symbol = str(info.get("custom_currency_symbol") or "¤")
            else:
                dtype, symbol = "USD", "$"
    except Exception:
        pass
    return {"success": True, "total": total, "used": used, "remaining": remaining,
            "symbol": symbol, "display_type": dtype}


def _unload_engine_one(root, name, timeout):
    """卸载 Basalt/Strata 里的一个模型；兼容 /models/unload 与新版的 /unload。返回 (成功, 错误)。"""
    last = ""
    for route in ("/models/unload", "/unload"):
        try:
            r = requests.post(root + route, json={"model": name}, timeout=timeout)
        except Exception as e:
            last = str(e)
            continue
        if r.status_code == 409:
            return False, "busy"
        if r.status_code == 200:
            try:
                obj = r.json()
            except Exception:
                last = "接口返回的不是 JSON（没有卸载接口）"
                continue
            if not isinstance(obj, dict):
                last = "接口返回的不是 JSON 对象"
                continue
            st = obj.get("status")
            if st is None or st in ("unloaded", "not loaded", "ok", "success"):
                return True, ""
            last = str(st)
        else:
            last = "HTTP %s" % r.status_code
    return False, last


def _strata_state(root, timeout):
    """Strata 桌面版宿主的 /api/native：能取到 instances 才是它，普通引擎返回 None。"""
    try:
        r = requests.get(root + "/api/native", timeout=timeout)
        if r.status_code != 200:
            return None
        data = r.json()
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("instances"), list):
        return None
    return data


def _unload_strata(root, model, timeout):
    """Strata 桌面版：POST /api/native/instances/{id}/unload，再复查 /api/native。
    返回 (成功, 说明)；不是 Strata 时返回 None，交给通用卸载接口。"""
    state = _strata_state(root, timeout)
    if state is None:
        return None
    insts = [i for i in (state.get("instances") or []) if isinstance(i, dict) and i.get("id")]
    if not insts:
        return True, ""              # 本来就没有加载中的模型
    targets = [i for i in insts if model and (
        str(i.get("model") or "") == model
        or model in [str(a) for a in (i.get("aliases") or [])])]
    targets = targets or insts
    done = []
    for it in targets:
        try:
            r = requests.post(root + "/api/native/instances/%s/unload" % it["id"],
                              json={}, timeout=timeout)
        except Exception as e:
            return False, str(e)
        if r.status_code != 200:
            note = ""
            try:
                err = r.json()
                if isinstance(err, dict):
                    note = str(err.get("error") or err.get("message") or "")
            except Exception:
                pass
            return False, "Strata 卸载失败：%s" % (note or ("HTTP %s" % r.status_code))
        done.append(str(it.get("model") or it.get("label") or it["id"]))
    left = [i for i in (_strata_state(root, 4) or {}).get("instances") or [] if isinstance(i, dict)]
    if left:
        return False, "模型仍在显存中：" + ", ".join(
            str(i.get("model") or i.get("label") or i.get("id")) for i in left)
    return True, ", ".join(done)


def _unload_engine(root, model, timeout, include_strata=True):
    """Basalt/Strata：卸载当前模型，顺带卸掉 /v1/models 里仍标记为 loaded 的模型。"""
    if include_strata:
        native = _unload_strata(root, model, timeout)
        if native is not None:
            return native
    done = []
    if model:
        ok, err = _unload_engine_one(root, model, timeout)
        if err == "busy":
            return False, "模型正在推理中，请等当前回答结束后再卸载"
        if ok:
            done.append(model)
    # 退出时超时只给 1 秒，不再遍历模型列表，避免拖住关窗
    if timeout > 2:
        try:
            lr = requests.get(root + "/v1/models", timeout=timeout)
            if lr.status_code == 200:
                for it in (lr.json().get("data") or []):
                    if not isinstance(it, dict):
                        continue
                    st = it.get("status")
                    value = st.get("value") if isinstance(st, dict) else st
                    mid = it.get("id")
                    if value == "loaded" and mid and mid not in done:
                        ok, _ = _unload_engine_one(root, mid, timeout)
                        if ok:
                            done.append(mid)
        except Exception:
            pass
    if done:
        # 复查 /v1/models：有的接口会回 200 但模型仍在显存（比如返回网页兜底页）
        try:
            lr = requests.get(root + "/v1/models", timeout=timeout)
            if lr.status_code == 200:
                still = []
                for it in (lr.json().get("data") or []):
                    if not isinstance(it, dict):
                        continue
                    st = it.get("status")
                    value = st.get("value") if isinstance(st, dict) else st
                    if value == "loaded":
                        still.append(str(it.get("id") or ""))
                if still:
                    return False, "模型仍在显存中：" + ", ".join(still)
        except Exception:
            pass
        return True, ", ".join(done)
    return False, "本地引擎未返回已卸载的模型"


def _unload_local(cfg, timeout=8, include_strata=True):
    """卸载本地模型：Ollama keep_alive=0 或 Basalt/Strata /models/unload。模型文件保留。
    include_strata=False 用于退出清理：Strata 的模型归它自己的界面管，关本程序不动它。"""
    cfg = cfg or {}
    base = str(cfg.get("base_url") or "").rstrip("/")
    model = str(cfg.get("model") or "")
    if not perf.is_local({"base_url": base}) or not model:
        return False, "当前不是本地模型接口"
    root = re.sub(r"/v\d+/?$", "", base)      # /v1 是 OpenAI 兼容前缀，原生 API 不带
    # 明确选了 Basalt/Strata 就先走它，省一次无谓的 Ollama 请求；否则先试 Ollama
    engine_first = cfg.get("provider") in ("basalt", "strata")
    order = ("engine", "ollama") if engine_first else ("ollama", "engine")
    errs = []
    for kind in order:
        if kind == "ollama":
            try:
                r = requests.post(root + "/api/generate",
                                  json={"model": model, "keep_alive": 0, "stream": False},
                                  timeout=timeout)
                if r.status_code == 200:
                    try:
                        obj = r.json()
                    except Exception:
                        obj = None
                    # 不是 Ollama 的 JSON（比如网页兜底页）就不能算卸载成功
                    if isinstance(obj, dict):
                        return True, model
                    errs.append("接口返回的不是 Ollama JSON")
                else:
                    errs.append("Ollama 返回 %s" % r.status_code)
            except Exception as e:
                errs.append(str(e))
        else:
            ok, msg = _unload_engine(root, model, timeout, include_strata)
            if ok:
                return True, msg or model
            if "正在推理" in msg:
                return False, msg
            errs.append(msg)
    return False, "；".join(errs)[:300]


def _ensure_local_loaded(cfg, on_status=None):
    """发消息前确保本地模型已在显存里：Strata 卸载后必须显式加载（Ollama 会按需自载）。
    不需要加载时立即返回；加载失败抛 RuntimeError（消息直接给用户看）。"""
    base = str(cfg.get("base_url") or "").rstrip("/")
    model = str(cfg.get("model") or "")
    if not model or not perf.is_local({"base_url": base}):
        return
    root = re.sub(r"/v\d+/?$", "", base)
    state = _strata_state(root, 3)
    if state is None:
        return

    def _insts(st):
        return [i for i in (st.get("instances") or []) if isinstance(i, dict)]

    def _ready(insts):
        return any(str(i.get("model") or "") == model and i.get("status") == "ready"
                   for i in insts)

    insts = _insts(state)
    if _ready(insts):
        return                     # 已经加载好了
    loading = any(str(i.get("model") or "") == model
                  and i.get("status") in ("loading", "starting") for i in insts)
    if not loading:
        if on_status:
            on_status("本地模型未加载，正在加载 %s（大约需要半分钟到两分钟）…" % model)
        try:
            r = requests.post(root + "/api/native/operations",
                              json={"kind": "load",
                                    "args": {"model": model, "multiple": False}},
                              timeout=15)
        except Exception as e:
            raise RuntimeError("加载本地模型失败：%s（可到 Strata 里手动加载）" % e)
        if r.status_code not in (200, 202):
            note = ""
            try:
                err = r.json()
                if isinstance(err, dict):
                    note = str(err.get("error") or err.get("message") or "")
            except Exception:
                pass
            raise RuntimeError("加载本地模型失败：%s" % (note or ("HTTP %s" % r.status_code)))
    # 等它变成 ready；大模型要一两分钟，期间前端一直显示状态行
    deadline = time.time() + 480
    while time.time() < deadline:
        if _STOP_FLAG.get("on"):
            raise RuntimeError("已停止")
        time.sleep(2)
        st = _strata_state(root, 5) or {}
        insts = _insts(st)
        if _ready(insts):
            if on_status:
                on_status("模型已加载，开始回答…")
            return
        jobs = [j for j in (st.get("jobs") or [])
                if isinstance(j, dict) and j.get("kind") == "load"]
        last = jobs[-1] if jobs else None
        if last and last.get("state") in ("error", "cancelled"):
            raise RuntimeError("加载本地模型失败：%s" % (last.get("error") or last.get("state")))
    raise RuntimeError("加载本地模型超时，请到 Strata 里查看模型状态")


# ---------- data/tmp 自动清理 ----------
TMP_KEEP_DAYS = 7
TMP_MAX_MB = 500


def _referenced_tmp_names():
    """data/tmp 里仍被会话引用的文件名。
    覆盖三种写法：附件 "tmp/xxx.png"、Windows 绝对路径 "…\\tmp\\xxx.png"、
    工具成品图链接 "/api/dl?name=xxx.png"（可能 URL 编码）。
    有会话在最近 10 分钟内被写过时返回 None，本轮跳过清理，避免读到写了一半的文件。"""
    from urllib.parse import unquote
    names = set()
    now = time.time()
    try:
        entries = os.listdir(session.SESSIONS_DIR)
    except Exception:
        return set()
    ext = r"([^\"\\/\r\n]{1,160}\.(?:png|jpe?g|webp|gif|bmp))"
    for fn in entries:
        if not fn.endswith(".json") or fn == "index.json":
            continue
        fp = os.path.join(session.SESSIONS_DIR, fn)
        try:
            if now - os.stat(fp).st_mtime < 600:
                return None
            with open(fp, "r", encoding="utf-8") as f:
                raw = f.read()
        except OSError:
            continue
        except Exception:
            continue
        names.update(re.findall(r"tmp[\\/]{1,2}" + ext, raw, re.I))
        for m in re.findall(r"[?&]name=([^\"&\s<>]{1,240})", raw):
            try:
                v = os.path.basename(unquote(m).strip())
            except Exception:
                continue
            if re.search(r"\.(?:png|jpe?g|webp|gif|bmp)$", v, re.I):
                names.add(v)
    return names


def _cleanup_tmp(keep_days=TMP_KEEP_DAYS, max_mb=TMP_MAX_MB):
    """删掉超过保留期、以及总量超限时最旧且不再被引用的临时图片。
    被会话引用的文件永远保留；1 小时内新文件也不动，避免误删正在发送的图。"""
    tdir = session.TMP_DIR
    if not os.path.isdir(tdir):
        return
    # 技能导入解压出的临时目录按超龄单独清理，不受图片引用判断影响
    removed_dirs = skills.cleanup_stale_tmp()
    refs = _referenced_tmp_names()
    if refs is None:          # 有会话正在写入，这轮先不清理
        return
    now = time.time()
    files = []
    for fn in os.listdir(tdir):
        fp = os.path.join(tdir, fn)
        try:
            st = os.stat(fp)
        except OSError:
            continue
        if os.path.isfile(fp):
            files.append((st.st_mtime, st.st_size, fn))
    total = sum(s for _, s, _ in files)
    removed = 0
    for mt, sz, fn in sorted(files):          # 最旧的先处理
        if fn in refs or (now - mt) < 3600:
            continue
        if (now - mt) > keep_days * 86400 or total > max_mb * 1024 * 1024:
            try:
                os.remove(os.path.join(tdir, fn))
                total -= sz
                removed += 1
            except OSError:
                pass
    if removed or removed_dirs:
        blog.log("临时文件清理：图片 %d 个、导入临时目录 %d 个，剩余约 %.1f MB"
                 % (removed, removed_dirs, total / 1048576.0))


def _tmp_cleaner_loop():
    while True:
        try:
            _cleanup_tmp()
        except Exception as e:
            blog.log("临时图片清理失败：" + str(e))
        time.sleep(6 * 3600)


def _sandbox_cleaner_loop():
    """每小时按保留期与配额清理一次沙盒；启动时先跑一轮。"""
    while True:
        try:
            sandbox.cleanup(config.load())
        except Exception as e:
            blog.log("沙盒清理失败：" + str(e))
        time.sleep(3600)


# ---------- 历史按 token 预算截断 ----------
def _msg_text(m):
    c = (m or {}).get("content")
    if isinstance(c, list):
        return " ".join(str(p.get("text") or "") for p in c
                        if isinstance(p, dict) and p.get("type") == "text")
    return str(c or "")


def _trim_history(history, budget, reserve=2000):
    """超出预算时保留最近的消息，并把更早的对话压成一段文字提要。
    不额外调用模型，避免为了省费用反而多花钱。reserve 是系统提示词/本轮图片的预留量。
    返回 (消息列表, 是否截断)。"""
    try:
        budget = int(budget or 0)
    except (TypeError, ValueError):
        budget = 0
    if budget <= 0 or not history:
        return history, False
    budget = max(800, budget - max(0, int(reserve or 0)))
    est = lambda m: llm._est_tokens(_msg_text(m)) + 8
    if sum(est(m) for m in history) <= budget:
        return history, False
    keep, used = [], 0
    for m in reversed(history):
        t = est(m)
        if used + t > budget and keep:
            break
        keep.append(m)
        used += t
    keep.reverse()
    cut = history[:len(history) - len(keep)]
    lines = []
    max_note = max(120, min(800, budget // 4))     # 提要本身也不能太大，预算很小时按比例收缩
    for m in cut[-30:]:
        txt = re.sub(r"\s+", " ", _msg_text(m)).strip()
        if not txt:
            continue
        who = "用户" if m.get("role") == "user" else ("助手" if m.get("role") == "assistant" else "系统")
        cand = "- %s：%s%s" % (who, txt[:60], "…" if len(txt) > 60 else "")
        if llm._est_tokens("\n".join(lines + [cand])) > max_note:
            break
        lines.append(cand)
    note = ("【更早的 %d 条对话已为节省上下文省略，以下是提要】\n%s"
            % (len(cut), "\n".join(lines)))
    return [{"role": "system", "content": note}] + keep, True


class Api:
    def __init__(self):
        self._win_state_saved = False

    def win_min(self):
        try: webview.windows[0].minimize()
        except Exception: pass

    def win_max(self):
        try: webview.windows[0].maximize()
        except Exception: pass

    def win_restore(self):
        try: webview.windows[0].restore()
        except Exception: pass

    def win_is_max(self):
        try:
            hwnd = _CHROME_HWND
            if not hwnd:
                return False
            return bool(_U32.IsZoomed(hwnd))
        except Exception:
            return False

    def _save_window_state(self, force=False):
        """保存主窗口尺寸/最大化状态，下次启动恢复。"""
        if self._win_state_saved and not force:
            return
        try:
            cfg = config.load()
            width = height = 0
            w = webview.windows[0] if webview.windows else None
            if w is not None:
                try:
                    width = int(getattr(w, "width", 0) or 0)
                    height = int(getattr(w, "height", 0) or 0)
                except Exception:
                    width = height = 0
            if width < 820 or height < 560:
                cur = _WINMEM.get("cur")
                if cur:
                    width = int(cur.get("w", 0) or 0)
                    height = int(cur.get("h", 0) or 0)
            if width >= 820 and height >= 560 and not self.win_is_max():
                cfg["win_width"] = width
                cfg["win_height"] = height
            cfg["win_maximized"] = bool(self.win_is_max())
            config.save(cfg)
            self._win_state_saved = True
        except Exception as e:
            blog.log("保存窗口尺寸失败：" + str(e))

    def _save_conn_window_state(self, w):
        try:
            width = int(getattr(w, "width", 0) or 0)
            height = int(getattr(w, "height", 0) or 0)
            if width <= 0 or height <= 0:
                return
            cfg = config.load()
            if width >= 640:
                cfg["conn_width"] = width
                cfg["conn_height"] = height
            else:
                cfg["conn_form_width"] = width
                cfg["conn_form_height"] = height
            config.save(cfg)
        except Exception:
            pass

    def _conn_dims(self, mode):
        cfg = config.load()
        if mode:
            return (cfg["conn_form_width"], cfg["conn_form_height"],
                    460, 560)
        return (cfg["conn_width"], cfg["conn_height"], 640, 480)

    def win_toggle_max(self):
        before = self.win_is_max()
        if before:
            self.win_restore()
        else:
            self.win_max()
        return not before

    def win_close(self):
        self._save_window_state()
        _STOP_FLAG["on"] = True   # 立刻停止正在流式生成的线程
        localops.deny_all("窗口已关闭")
        # 先关所有二级窗口，否则 webview 主循环不退出，WebView2 子进程会残留占内存
        for w in list(webview.windows[1:]):
            try: self._save_conn_window_state(w)
            except Exception: pass
            try: w.destroy()
            except Exception: pass
        try: webview.windows[0].destroy()
        except Exception: pass

    def start_drag(self):
        _post_nc(2)  # HTCAPTION

    def start_resize(self, ht):
        try: _post_nc(int(ht))
        except Exception: pass

    def open_connections(self, mode="", pid=""):
        """打开二级窗口：mode=add/edit 时是只含表单的小窗（类似确认对话框）"""
        try:
            url = "http://127.0.0.1:%d/connections.html" % PORT
            from urllib.parse import quote
            qs = []
            if mode:
                qs.append("mode=" + quote(str(mode)))
            if pid:
                qs.append("id=" + quote(str(pid)))
            if qs:
                url += "?" + "&".join(qs)
            conn_w, conn_h, min_w, min_h = self._conn_dims(mode)
            for w in list(webview.windows):
                if getattr(w, "title", "") == "连接管理":
                    try:
                        self._save_conn_window_state(w)
                        w.load_url(url)
                        w.show()
                        try:
                            w.resize(conn_w, conn_h)
                        except Exception:
                            pass
                    except Exception:
                        pass
                    return True
            webview.create_window(
                "连接管理", url,
                js_api=self, width=conn_w, height=conn_h,
                min_size=(min_w, min_h),
                background_color="#0b0e0d",
            )
            blog.log("已打开连接管理窗口" + ("（%s）" % mode if mode else ""))
            return True
        except Exception as e:
            blog.log("打开连接管理窗口失败：" + str(e))
            return False

    def close_connections(self):
        try:
            for w in reversed(webview.windows):
                if getattr(w, "title", "") == "连接管理":
                    self._save_conn_window_state(w)
                    w.destroy()
                    break
        except Exception:
            pass

    def pick_folder(self):
        window = webview.windows[0] if webview.windows else None
        if not window:
            return None
        result = window.create_file_dialog(webview.FOLDER_DIALOG)
        if not result:
            return None
        return result[0] if isinstance(result, (tuple, list)) else result

    def pick_zip(self):
        window = webview.windows[0] if webview.windows else None
        if not window:
            return None
        result = window.create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=False,
            file_types=("ZIP 技能包 (*.zip)", "所有文件 (*.*)"),
        )
        if not result:
            return None
        return result[0] if isinstance(result, (tuple, list)) else result

    def pick_md(self):
        window = webview.windows[0] if webview.windows else None
        if not window:
            return None
        result = window.create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=False,
            file_types=("技能文件 (*.md)", "所有文件 (*.*)"),
        )
        if not result:
            return None
        return result[0] if isinstance(result, (tuple, list)) else result

    def save_sandbox_file(self, fid):
        """沙盒文件另存为：用户在原生对话框里选位置，复制过去。"""
        import shutil
        path, entry = sandbox.file_path(str(fid or ""))
        if not path:
            return None
        name = entry.get("name") or os.path.basename(path)
        ext = (entry.get("ext") or "").lower()
        window = webview.windows[0] if webview.windows else None
        if not window:
            return None
        label = sandbox.KIND_LABELS.get(ext) or (ext.upper() if ext else "文件")
        try:
            if ext:
                dest = window.create_file_dialog(
                    webview.SAVE_DIALOG, save_filename=name,
                    file_types=("%s (*.%s)" % (label, ext), "所有文件 (*.*)"),
                )
            else:
                dest = window.create_file_dialog(webview.SAVE_DIALOG, save_filename=name)
        except TypeError:
            dest = window.create_file_dialog(webview.SAVE_DIALOG, save_filename=name)
        if not dest:
            return None
        dest = dest[0] if isinstance(dest, (tuple, list)) else dest
        try:
            shutil.copyfile(path, dest)
            blog.log("沙盒另存为：%s → %s" % (name, dest))
            return dest
        except Exception:
            return None

    def open_sandbox_file(self, fid):
        """聊天里点文件卡片：用系统默认程序直接打开沙盒文件。"""
        path, entry = sandbox.file_path(str(fid or ""))
        if not path:
            return "文件已被清理，找不到原文件"
        try:
            os.startfile(path)
            return ""
        except Exception as e:
            return str(e)

    def open_preview(self, fid):
        """在屏幕右侧弹出/复用文件预览窗口（Excel/Word 等内嵌查看）。"""
        try:
            path, entry = sandbox.file_path(str(fid or ""))
            if not path:
                return "文件已被清理"
            url = "http://127.0.0.1:%d/preview.html?id=%s" % (PORT, str(fid))
            try:
                sw = int(ctypes.windll.user32.GetSystemMetrics(0))
                sh = int(ctypes.windll.user32.GetSystemMetrics(1))
            except Exception:
                sw, sh = 1920, 1080
            ww = max(760, int(sw * 0.46))
            wh = max(560, int(sh * 0.86))
            wx = max(0, sw - ww - 24)
            wy = max(0, int(sh * 0.06))
            for w in list(webview.windows):
                if getattr(w, "title", "") == "文件预览":
                    try:
                        w.load_url(url)
                        w.show()
                        try:
                            w.move(wx, wy)
                        except Exception:
                            pass
                        try:
                            w.resize(ww, wh)
                        except Exception:
                            pass
                    except Exception:
                        pass
                    return ""
            webview.create_window(
                "文件预览", url,
                js_api=self, width=ww, height=wh, x=wx, y=wy,
                min_size=(680, 480),
                background_color="#0f1420",
            )
            blog.log("已打开文件预览窗口：" + str(entry.get("name") or fid))
            return ""
        except Exception as e:
            blog.log("打开文件预览窗口失败：" + str(e))
            return str(e)

    def save_card_image(self, name):
        """原生另存为：把工具生成的成品图保存到用户选的位置"""
        import shutil
        name = os.path.basename(str(name or ""))
        if not name or not re.fullmatch(r"[^\x00-\x1f/\\:*?\"<>|]{1,120}", name):
            return None
        src = os.path.join(TMP_DIR, name)
        if not os.path.isfile(src):
            return None
        window = webview.windows[0] if webview.windows else None
        if not window:
            return None
        try:
            dest = window.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=name,
                file_types=("PNG 图片 (*.png)", "所有文件 (*.*)"),
            )
        except TypeError:
            dest = window.create_file_dialog(webview.SAVE_DIALOG, save_filename=name)
        if not dest:
            return None
        dest = dest[0] if isinstance(dest, (tuple, list)) else dest
        try:
            shutil.copyfile(src, dest)
            return dest
        except Exception:
            return None


def _xlsx_cell_style(cell):
    """提取单元格基础样式：粗体/斜体/字色/背景/对齐/换行。"""
    st = {}
    try:
        f = cell.font
        if f:
            if f.bold:
                st["b"] = 1
            if f.italic:
                st["i"] = 1
            rgb = getattr(getattr(f, "color", None), "rgb", None)
            if isinstance(rgb, str) and len(rgb) == 8 and rgb[:2] != "00":
                st["c"] = "#" + rgb[2:].lower()
    except Exception:
        pass
    try:
        fill = cell.fill
        if fill and fill.fill_type == "solid":
            rgb = getattr(fill.fgColor, "rgb", None)
            if isinstance(rgb, str) and len(rgb) == 8 and rgb[:2] != "00":
                st["bg"] = "#" + rgb[2:].lower()
    except Exception:
        pass
    try:
        al = cell.alignment
        if al:
            if al.horizontal in ("left", "center", "right"):
                st["al"] = al.horizontal
            if al.vertical in ("top", "center", "bottom"):
                st["av"] = al.vertical
            if al.wrap_text:
                st["w"] = 1
    except Exception:
        pass
    return st


def _xlsx_preview_payload(path):
    """把 xlsx 转成前端好渲染的结构：值 + 基础样式 + 合并 + 列宽（只读预览）。"""
    import datetime as _dt
    from openpyxl import load_workbook
    wb = load_workbook(path, data_only=True, read_only=False)
    sheets = []
    for ws in wb.worksheets[:10]:
        if getattr(ws, "sheet_state", "visible") != "visible":
            continue
        max_r = min(ws.max_row or 0, 400)
        max_c = min(ws.max_column or 0, 60)
        cells = {}
        for row in ws.iter_rows(min_row=1, max_row=max_r, max_col=max_c):
            for cell in row:
                st = _xlsx_cell_style(cell)
                v = cell.value
                if v is None:
                    if st:
                        cells["%d,%d" % (cell.row - 1, cell.column - 1)] = st
                    continue
                if isinstance(v, _dt.datetime):
                    v = v.strftime("%Y-%m-%d %H:%M") if (v.hour or v.minute) else v.strftime("%Y-%m-%d")
                elif isinstance(v, _dt.date):
                    v = v.strftime("%Y-%m-%d")
                elif isinstance(v, _dt.time):
                    v = v.strftime("%H:%M")
                elif isinstance(v, float) and v.is_integer():
                    v = int(v)
                else:
                    v = str(v)
                item = {"v": v}
                item.update(st)
                cells["%d,%d" % (cell.row - 1, cell.column - 1)] = item
        colw = []
        for ci in range(max_c):
            letter = ws.cell(row=1, column=ci + 1).column_letter
            dim = ws.column_dimensions.get(letter) if letter in ws.column_dimensions else None
            w = getattr(dim, "width", None) if dim else None
            colw.append(int(w * 8 + 6) if w else 0)
        merges = []
        for rng in ws.merged_cells.ranges:
            merges.append([rng.min_row - 1, rng.min_col - 1, rng.max_row - 1, rng.max_col - 1])
        sheets.append({"name": ws.title, "rows": max_r, "cols": max_c,
                       "colw": colw, "merges": merges[:400], "cells": cells})
    return sheets


def _docx_preview_payload(path):
    """把 docx 转成块列表：标题/段落（带 run 样式）/列表/表格。"""
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    doc = Document(path)
    blocks = []
    for child in doc.element.body.iterchildren():
        if len(blocks) >= 900:
            break
        tag = child.tag.split("}")[-1]
        if tag == "p":
            p = Paragraph(child, doc)
            try:
                sname = (p.style.name or "").lower()
            except Exception:
                sname = ""
            block = {"t": "p"}
            m = re.match(r"heading\s*(\d)", sname)
            if m:
                block["h"] = min(int(m.group(1)), 4)
            elif sname in ("title", "subtitle"):
                block["h"] = 1 if sname == "title" else 2
            elif "list bullet" in sname:
                block["li"] = "ul"
            elif "list number" in sname:
                block["li"] = "ol"
            runs = []
            for r in p.runs:
                if not r.text:
                    continue
                rr = {"t": r.text}
                try:
                    if r.bold:
                        rr["b"] = 1
                    if r.italic:
                        rr["i"] = 1
                    if r.underline:
                        rr["u"] = 1
                except Exception:
                    pass
                runs.append(rr)
            if not runs:
                txt = p.text
                if not txt.strip():
                    continue
                runs = [{"t": txt}]
            block["runs"] = runs
            blocks.append(block)
        elif tag == "tbl":
            tbl = Table(child, doc)
            rows = []
            for row in tbl.rows[:60]:
                rows.append([c.text for c in row.cells[:12]])
            blocks.append({"t": "table", "rows": rows})
    return blocks


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    _client_gone = False

    def handle_one_request(self):
        """浏览器刷新/关窗会强制断开 keep-alive 连接，这里吞掉，避免刷一屏堆栈"""
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def _json(self, data, status=200):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _sse_start(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

    def _sse(self, event, data):
        # 前端断开后继续写会抛 ConnectionResetError，把整段回答连同保存一起打断；
        # 这里只停写，让生成跑完并正常落盘，刷新页面就能看到结果
        if self._client_gone:
            return
        raw = ("event: %s\ndata: %s\n\n" % (event, json.dumps(data, ensure_ascii=False))).encode("utf-8")
        try:
            self.wfile.write(raw)
            self.wfile.flush()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self._client_gone = True

    def _static(self, path):
        name = os.path.basename(path) or "index.html"
        if not name.endswith((".html", ".js", ".css", ".png", ".svg", ".ico")):
            name = "index.html"
        fp = os.path.join(WEB_DIR, name)
        if not os.path.exists(fp):
            self.send_error(404)
            return
        ctype = {".html": "text/html", ".js": "application/javascript", ".css": "text/css",
                 ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}.get(
            os.path.splitext(fp)[1], "application/octet-stream")
        with open(fp, "rb") as f:
            raw = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _img(self):
        """图片中转：带 UA/Referer 代取，绕开防盗链；只允许公网 http(s)，
        重定向逐跳校验，防止被跳到内网/回环地址。"""
        from urllib.parse import parse_qs, unquote, urljoin
        u = unquote((parse_qs(urlparse(self.path).query).get("u") or [""])[0])
        r = None
        try:
            for _ in range(4):
                p = urlparse(u)
                host = (p.hostname or "").lower()
                if not _is_public_url(u):
                    raise ValueError("bad url")
                r = requests.get(u, stream=True, timeout=15, allow_redirects=False, headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                    "Referer": p.scheme + "://" + host + "/",
                })
                loc = r.headers.get("Location")
                if r.status_code in (301, 302, 303, 307, 308) and loc:
                    r.close()
                    r = None
                    u = urljoin(u, loc)
                    continue
                break
            if r is None:
                raise ValueError("too many redirects")
            try:
                ctype = r.headers.get("Content-Type", "image/jpeg")
                if r.status_code != 200 or not ctype.lower().startswith("image/"):
                    self.send_error(404)
                    return
                max_len = 12 * 1024 * 1024       # 超过 12MB 的中转图不接，避免整张读进内存
                try:
                    clen = int(r.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    clen = 0
                if clen and clen > max_len:
                    self.send_error(404)
                    return
                data = r.raw.read(max_len + 1, decode_content=True)
                if len(data) > max_len:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                self.wfile.write(data)
            finally:
                r.close()
        except Exception:
            try:
                self.send_error(404)
            except Exception:
                pass

    def _dl(self):
        """下载工具生成的成品文件（只允许 data/tmp 下的文件，防目录穿越）"""
        from urllib.parse import parse_qs
        q = parse_qs(urlparse(self.path).query)
        name = os.path.basename((q.get("name") or [""])[0])
        inline = (q.get("inline") or [""])[0] == "1"
        if not name or not re.fullmatch(r"[^\x00-\x1f/\\:*?\"<>|]{1,120}", name):
            return self.send_error(404)
        fp = os.path.join(TMP_DIR, name)
        if not os.path.isfile(fp):
            return self.send_error(404)
        ctype = "image/png" if name.lower().endswith(".png") else "application/octet-stream"
        with open(fp, "rb") as f:
            raw = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        if not inline:
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % name.replace('"', ''))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def _sandbox_dl(self):
        """下载沙盒里的文件：只允许索引里登记过的 id（防目录穿越）。"""
        from urllib.parse import parse_qs, quote
        q = parse_qs(urlparse(self.path).query)
        fid = (q.get("id") or [""])[0]
        inline = (q.get("inline") or [""])[0] == "1"
        path, entry = sandbox.file_path(fid)
        if not path:
            return self.send_error(404)
        ext = (entry.get("ext") or "").lower()
        ctype = sandbox.MIME.get(ext, "application/octet-stream")
        with open(path, "rb") as f:
            raw = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        if not inline:
            name = quote(entry.get("name") or "file")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + name)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if ext in ("html", "htm", "svg"):
            # 预览的 HTML/SVG 按不可信内容对待：禁用同源，防止恶意页面读本机接口里的密钥
            self.send_header("Content-Security-Policy", "sandbox allow-scripts")
        self.end_headers()
        self.wfile.write(raw)

    def _sandbox_preview(self):
        """预览数据：xlsx/docx 解析成结构化 JSON；图片/PDF/HTML 给内联地址。"""
        from urllib.parse import parse_qs
        q = parse_qs(urlparse(self.path).query)
        fid = (q.get("id") or [""])[0]
        path, entry = sandbox.file_path(fid)
        if not path:
            return self._json({"ok": False, "message": "文件已被清理"})
        ext = (entry.get("ext") or os.path.splitext(path)[1].lstrip(".")).lower()
        try:
            size = os.path.getsize(path)
        except Exception:
            size = 0
        payload = {"ok": True, "name": entry.get("name") or os.path.basename(path),
                   "ext": ext, "size": size}
        try:
            if ext in ("xlsx", "xlsm"):
                payload["kind"] = "sheet"
                payload["sheets"] = _xlsx_preview_payload(path)
            elif ext == "docx":
                payload["kind"] = "doc"
                payload["blocks"] = _docx_preview_payload(path)
            elif ext in ("png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "pdf", "html"):
                payload["kind"] = {"pdf": "pdf", "html": "html"}.get(ext, "image")
                payload["url"] = "/api/sandbox/dl?id=%s&inline=1" % fid
            elif ext in ("txt", "md", "csv", "json", "log", "py", "js", "css",
                         "xml", "yml", "yaml", "ini", "bat", "ps1"):
                if size > 800 * 1024:
                    payload["kind"] = "unsupported"
                    payload["hint"] = "文件太大，请用默认程序打开"
                else:
                    payload["kind"] = "text"
                    with open(path, "rb") as f:
                        raw = f.read()
                    for enc in ("utf-8-sig", "utf-8", "gbk", "latin-1"):
                        try:
                            payload["text"] = raw.decode(enc)
                            break
                        except Exception:
                            continue
                    else:
                        payload["text"] = ""
            elif ext == "pptx":
                payload["kind"] = "unsupported"
                payload["hint"] = "PPT 暂不支持内置预览，点「用默认程序打开」查看"
            else:
                payload["kind"] = "unsupported"
                payload["hint"] = "该类型暂不支持内置预览"
        except Exception as e:
            payload = {"ok": False, "message": "解析失败：%s" % e}
        return self._json(payload)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/dl":
            return self._dl()
        if path == "/api/sandbox":
            return self._json(sandbox.panel(config.load()))
        if path == "/api/sandbox/dl":
            return self._sandbox_dl()
        if path == "/api/sandbox/preview":
            return self._sandbox_preview()
        if path == "/api/img":
            return self._img()
        if path == "/api/config":
            return self._json(config.load())
        if path == "/api/perf":
            return self._json(perf.snapshot(config.load()))
        if path == "/api/quota":
            try:
                from urllib.parse import parse_qs
                pid = (parse_qs(urlparse(self.path).query).get("pid") or [""])[0]
                cfg = config.load()
                if pid:
                    p = (cfg.get("profiles") or {}).get(pid) or {}
                    # 别的连接没配密钥时不要拿“当前接口”的密钥去查，避免把密钥发给第三方站点
                    base, key = str(p.get("base_url") or ""), str(p.get("api_key") or "")
                    if pid == (cfg.get("provider") or ""):
                        # 旧配置可能只把密钥存在顶层，这里兜底，避免分组查不到额度
                        base = base or str(cfg.get("base_url") or "")
                        key = key or str(cfg.get("api_key") or "")
                    if not base:
                        return self._json({"success": False, "message": "接口不存在"})
                    return self._json(_quota_snapshot(base, key))
                return self._json(_quota_snapshot())
            except Exception as e:
                return self._json({"success": False, "message": str(e)})
        if path == "/api/logs":
            from urllib.parse import parse_qs
            q = parse_qs(urlparse(self.path).query)
            n = int(q.get("since", ["0"])[0])
            return self._json({"logs": blog.bus.since(n), "seq": blog.bus.seq})
        if path == "/api/sessions":
            return self._json(session.list_sessions())
        if path == "/api/skills":
            return self._json(skills.list_skills())
        if path == "/api/market":
            return self._json(market.list_items())
        if path == "/api/skills/detail":
            from urllib.parse import parse_qs
            name = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
            detail = skills.get_skill(name)
            if detail:
                return self._json(detail)
            return self._json({"error": "not found"}, 404)
        if path == "/api/market/remote":
            from urllib.parse import parse_qs
            url = (parse_qs(urlparse(self.path).query).get("url") or [""])[0]
            try:
                return self._json(market.remote_catalog(url))
            except Exception as e:
                return self._json({"error": str(e)}, 400)
        if path.startswith("/api/session/"):
            return self._json(session.get_session(path.rsplit("/", 1)[-1]) or {})
        if path.startswith("/api/"):
            return self._json({"error": "not found"}, 404)
        return self._static(path)

    def do_POST(self):
        path = urlparse(self.path).path
        # 防 CSRF：浏览器跨站提交会带自己的 Origin；只放行本机页面和无 Origin 的本地调用
        origin = str(self.headers.get("Origin") or "").strip()
        if origin:
            allow = {"http://127.0.0.1:%d" % PORT, "http://localhost:%d" % PORT}
            if origin not in allow:
                return self._json({"error": "forbidden"}, 403)
        body = self._body()
        if path == "/api/config":
            old = config.load()
            saved = config.save(body)
            # 从本地模型切到别的接口时，让 Ollama 立刻释放内存/显存，而不是再留 5 分钟
            try:
                if (old.get("base_url") != saved.get("base_url")
                        or old.get("model") != saved.get("model")):
                    threading.Thread(target=_unload_local, args=(old,), daemon=True).start()
            except Exception:
                pass
            return self._json(saved)
        if path == "/api/models":
            cfg = config.load()
            cfg.update({k: v for k, v in body.items() if v})
            base = (cfg.get("base_url") or "").rstrip("/")
            if not base:
                return self._json({"ok": False, "models": [], "message": "请先填接口地址"})
            try:
                r = requests.get(
                    base + "/models",
                    headers={"Authorization": "Bearer " + cfg.get("api_key", "")},
                    timeout=20,
                )
                if r.status_code != 200:
                    return self._json({"ok": False, "models": [], "message": "接口返回 %s：%s" % (r.status_code, r.text[:200])})
                ids = [m.get("id") for m in (r.json().get("data") or []) if m.get("id")]
                ids = sorted(set(ids))
                return self._json({"ok": True, "models": ids})
            except Exception as e:
                return self._json({"ok": False, "models": [], "message": str(e)})
        if path == "/api/models/all":
            cfg = config.load()
            profiles = cfg.get("profiles") or {}
            groups, seen = [], set()

            def _collect(pid, item):
                item = item or {}
                base = str(item.get("base_url") or "").strip().rstrip("/")
                if not base.startswith(("http://", "https://")):
                    return
                key = (base, str(item.get("api_key") or ""))
                if key in seen:
                    return
                seen.add(key)
                models, err = [], ""
                import time as _time
                _t0 = _time.time()
                try:
                    r = requests.get(
                        base + "/models",
                        headers={"Authorization": "Bearer " + str(item.get("api_key") or "")},
                        timeout=6,
                    )
                    if r.status_code == 200:
                        models = sorted({m.get("id") for m in (r.json().get("data") or []) if m.get("id")})
                    else:
                        err = "接口返回 %s" % r.status_code
                except Exception as e:
                    err = str(e)[:120]
                cur = str(item.get("model") or "")
                if cur and cur not in models:
                    models.insert(0, cur)
                groups.append({"id": str(pid or "current"), "base_url": base,
                               "models": models, "ok": not err, "message": err,
                               "ms": int((_time.time() - _t0) * 1000)})

            _collect(cfg.get("provider") or "current",
                     {"base_url": cfg.get("base_url"), "api_key": cfg.get("api_key"), "model": cfg.get("model")})
            for pid, item in profiles.items():
                if isinstance(item, dict):
                    _collect(pid, item)
            return self._json({
                "groups": groups,
                "current": cfg.get("provider") or "",
                "current_model": cfg.get("model") or "",
            })
        if path == "/api/test":
            cfg = config.load()
            cfg.update({k: v for k, v in body.items() if v})
            try:
                r = requests.post(
                    cfg["base_url"].rstrip("/") + "/chat/completions",
                    headers={"Authorization": "Bearer " + cfg.get("api_key", ""),
                             "Content-Type": "application/json"},
                    json={"model": cfg.get("model", ""), "messages": [{"role": "user", "content": "hi"}],
                          "max_tokens": 5, "stream": False}, timeout=20)
                if r.status_code == 200:
                    return self._json({"ok": True})
                return self._json({"ok": False, "message": r.text[:300]})
            except Exception as e:
                return self._json({"ok": False, "message": str(e)})
        if path == "/api/sessions/new":
            return self._json(session.create_session(body.get("title") or "新对话"))
        if path == "/api/sessions/delete":
            session.delete_session(body.get("id", ""))
            return self._json({"ok": True})
        if path == "/api/sessions/rename":
            return self._json({"ok": bool(session.rename_session(body.get("id", ""), body.get("title", "")))})
        if path == "/api/variant/switch":
            try:
                sess = session.switch_variant(
                    body.get("session_id", ""),
                    int(body.get("index", -1)),
                    int(body.get("active", 0)),
                )
                return self._json({"ok": bool(sess), "session": sess})
            except Exception as e:
                return self._json({"ok": False, "message": str(e)})
        if path == "/api/sessions/clear_all":
            n = 0
            for s in session.list_sessions():
                session.delete_session(s.get("id", ""))
                n += 1
            return self._json({"ok": True, "sessions": n})
        if path == "/api/config/delete_profile":
            pid = str(body.get("id") or "").strip()
            cfg = config.load()
            profiles = cfg.get("profiles") or {}
            if pid not in profiles:
                return self._json({"ok": False, "message": "连接不存在"}, 404)
            removed = profiles.pop(pid)
            cfg["profiles"] = profiles
            # 删掉的是当前接口：切到剩下的第一个，没有就清空当前配置
            if cfg.get("provider") == pid:
                nxt = next(iter(profiles), None)
                if nxt and isinstance(profiles.get(nxt), dict):
                    p = profiles[nxt]
                    cfg.update({"provider": nxt, "base_url": p.get("base_url", ""),
                                "api_key": p.get("api_key", ""), "model": p.get("model", "")})
                else:
                    cfg.update({"provider": "", "base_url": "", "api_key": "", "model": ""})
            config.save(cfg)
            return self._json({"ok": True, "removed": removed.get("name", pid)})
        if path == "/api/config/clear_keys":
            cfg = config.load()
            cfg["api_key"] = ""
            for p in (cfg.get("profiles") or {}).values():
                if isinstance(p, dict):
                    p["api_key"] = ""
            config.save(cfg)
            return self._json({"ok": True})
        if path == "/api/import/scan":
            return self._json(skills.scan_folder(body.get("path", "")))
        if path == "/api/import/scan_zip":
            try:
                return self._json({"ok": True, "items": skills.scan_zip(body.get("path", ""))})
            except Exception as e:
                return self._json({"ok": False, "message": str(e), "items": []})
        if path == "/api/import/scan_file":
            try:
                return self._json({"ok": True, "items": skills.scan_file(body.get("path", ""))})
            except Exception as e:
                return self._json({"ok": False, "message": str(e), "items": []})
        if path == "/api/import/confirm":
            items = body.get("items", [])
            result = skills.import_items(items, body.get("mode", "overwrite"))
            try:
                skills.cleanup_import_tmp(items)   # 导入完成就清掉解压临时目录，避免 tmp 越来越肥
            except Exception:
                pass
            return self._json({"ok": True, **result})
        if path == "/api/skills/delete":
            skills.delete_skill(body.get("name", ""))
            return self._json({"ok": True})
        if path == "/api/skills/toggle":
            try:
                enabled = skills.set_skill_enabled(body.get("name", ""), bool(body.get("enabled")))
                return self._json({"ok": True, "enabled": enabled})
            except Exception as e:
                return self._json({"ok": False, "message": str(e)})
        if path == "/api/skills/save":
            try:
                entry = skills.save_skill(
                    body.get("name", ""),
                    body.get("description", ""),
                    body.get("category", ""),
                    body.get("body", ""),
                    body.get("old_name"),
                )
                return self._json({"ok": True, "skill": entry})
            except Exception as e:
                return self._json({"ok": False, "message": str(e)})
        if path == "/api/market/install":
            try:
                result = market.install(body.get("id", ""))
                return self._json({"ok": True, **result})
            except Exception as e:
                return self._json({"ok": False, "message": str(e)})
        if path == "/api/market/install_remote":
            try:
                result = market.install_remote(
                    body.get("name", ""),
                    body.get("description", ""),
                    body.get("category", ""),
                    body.get("url", ""),
                    body.get("content", ""),
                )
                return self._json({"ok": True, **result})
            except Exception as e:
                return self._json({"ok": False, "message": str(e)})
        if path == "/api/stop":
            _STOP_FLAG["on"] = True
            localops.deny_all("已停止生成")
            blog.log("收到停止生成请求")
            return self._json({"ok": True})
        if path == "/api/local_confirm":
            ok = localops.resolve(body.get("id"), bool(body.get("approved")),
                                  body.get("command"))
            return self._json({"ok": ok})
        if path == "/api/unload_model":
            return self._unload_model()
        if path == "/api/sandbox/delete":
            return self._json({"ok": sandbox.delete_file(body.get("id", ""))})
        if path == "/api/sandbox/tags":
            fid = body.get("id", "")
            ok = sandbox.set_tags(fid, body.get("tags") or [])
            entry = sandbox.get_entry(fid) or {}
            return self._json({"ok": ok, "tags": entry.get("tags") or []})
        if path == "/api/sandbox/keep":
            return self._json({"ok": sandbox.set_keep(body.get("id", ""), bool(body.get("keep")))})
        if path == "/api/sandbox/cleanup":
            removed = sandbox.cleanup(config.load())
            data = sandbox.panel(config.load())
            data.update({"ok": True, "removed": removed})
            return self._json(data)
        if path == "/api/chat":
            return self._chat(body)
        return self._json({"error": "not found"}, 404)

    def _unload_model(self):
        """卸载当前本地模型（Ollama keep_alive=0），模型文件保留在磁盘。"""
        try:
            ok, msg = _unload_local(config.load(), timeout=15)
            if ok:
                blog.log("已卸载本地模型：" + msg)
                return self._json({"ok": True, "model": msg})
            return self._json({"ok": False, "message": msg})
        except Exception as e:
            blog.log("卸载模型失败：" + str(e))
            return self._json({"ok": False, "message": str(e)})

    def _chat(self, body):
        sid = body.get("session_id", "")
        text = (body.get("message") or "").strip()
        atts = body.get("attachments") or []
        reuse = body.get("reuseFiles") or []
        thumbs = [str(x) for x in (body.get("imageThumbs") or [])
                  if str(x).startswith("data:image/")][:3]
        if not sid or not (text or atts or reuse):
            return self._json({"error": "缺少参数"}, 400)
        sess = session.get_session(sid)
        if not sess:
            return self._json({"error": "会话不存在"}, 404)

        # 编辑/重新生成：把该轮及之后的消息从历史里截掉，旧答案不再保留
        history = list(sess.get("messages", []))
        was_empty = not history
        try:
            cut = int(body.get("truncateCount"))
        except (TypeError, ValueError):
            cut = -1
        if 0 <= cut <= len(history):
            history = history[:cut]

        # 新上传的图片落盘只存路径；复用的图片从路径读回，都不让用户再传一次
        images, files, parts_txt = [], [], ([text] if text else [])
        edit_attachments = []   # 通用文件编辑可用的附件：{name, path}
        card_pngs = []   # 供 write_card_to_image 工具写入角色卡的 PNG 底图绝对路径
        uploaded_cards = []   # 从上传的角色卡 PNG 里读出的卡 JSON（供 AI 编辑）
        img_i = 0
        for a in atts:
            if not isinstance(a, dict):
                continue
            if a.get("type") == "image" and str(a.get("data") or "").startswith("data:image/"):
                if len(images) >= 3:
                    continue
                data = str(a["data"])
                images.append(data)
                png_data = str(a.get("png") or "")
                png_path = ""
                if png_data.startswith("data:image/png;"):
                    rel = _save_image(png_data)
                    if rel:
                        png_path = os.path.join(config.DATA_DIR, rel.replace("/", os.sep))
                        card_pngs.append(png_path)
                # 原始 PNG 保留 tEXt 元数据：读取内嵌角色卡，让 AI 能基于原卡编辑
                original = str(a.get("original") or "")
                if original.startswith("data:image/png;"):
                    try:
                        from core import cardpng
                        raw_bytes = base64.b64decode(original.split(",", 1)[1])
                        card_obj, _key = cardpng.read_card_from_png(raw_bytes)
                        if card_obj:
                            uploaded_cards.append(card_obj)
                            blog.log("读到上传的角色卡：" + str((card_obj.get("data") or {}).get("name") or ""))
                    except Exception as e:
                        blog.log("读取上传角色卡失败：" + str(e))
                img_path = _save_image(data)
                files.append({"kind": "image", "name": a.get("name") or "图片",
                              "path": img_path,
                              "pngPath": png_path,
                              "thumb": thumbs[img_i] if img_i < len(thumbs) else data})
                if img_path:
                    edit_attachments.append({"name": a.get("name") or "图片",
                                             "path": os.path.join(config.DATA_DIR, img_path.replace("/", os.sep))})
                img_i += 1
            elif a.get("type") == "text":
                content = str(a.get("text") or "")[:20000]
                att_name = a.get("name") or "文件"
                parts_txt.append("### 文件：%s\n%s" % (att_name, content))
                files.append({"kind": "text", "name": att_name, "text": content})
                att_path = _save_attachment_bytes(att_name, content.encode("utf-8"))
                if att_path:
                    edit_attachments.append({"name": att_name, "path": att_path})
        for f in reuse:
            if not isinstance(f, dict):
                continue
            if f.get("kind") == "image" and f.get("path"):
                if len(images) >= 3:
                    continue
                data = _load_image(f["path"])
                if data:
                    images.append(data)
                png_rel = str(f.get("pngPath") or "")
                png_path = ""
                if png_rel:
                    png_path = os.path.join(TMP_DIR, os.path.basename(png_rel))
                    if os.path.exists(png_path):
                        card_pngs.append(png_path)
                    else:
                        png_path = ""
                files.append({"kind": "image", "name": f.get("name") or "图片",
                              "path": f["path"], "pngPath": png_path, "thumb": f.get("thumb") or ""})
                edit_attachments.append({"name": f.get("name") or "图片", "path": f["path"]})
                img_i += 1
            elif f.get("kind") == "text":
                content = str(f.get("text") or "")[:20000]
                att_name = f.get("name") or "文件"
                parts_txt.append("### 文件：%s\n%s" % (att_name, content))
                files.append({"kind": "text", "name": att_name, "text": content})
                att_path = f.get("path") or _save_attachment_bytes(att_name, content.encode("utf-8"))
                if att_path:
                    edit_attachments.append({"name": att_name, "path": att_path})
        if uploaded_cards:
            card_text = json.dumps(uploaded_cards[0], ensure_ascii=False, indent=1)[:12000]
            parts_txt.append("### 上传的角色卡 PNG 里已内嵌的完整角色卡 JSON（用户要先编辑这张卡，按用户要求修改后输出完整 JSON，不要从零编造）：\n" + card_text)
        composed = "\n\n".join(parts_txt)
        stored = composed + (("（附图 %d 张）" % len(images)) if images else "")
        user_msg = {"role": "user", "content": stored, "raw": text}
        if files:
            user_msg["files"] = files          # 附件元信息（图片只有路径，不存大段 base64）
        if thumbs:
            user_msg["images"] = thumbs        # 仅供界面回显的缩略图，不发给模型
        history.append(user_msg)
        # 本轮没上传图片时，工具从会话历史里自动复用最近一张照片的 PNG 底图
        # （用户说「用上面那张照片」时不必重新上传）
        if not card_pngs:
            for m in reversed(history[:-1]):
                if not isinstance(m, dict) or m.get("role") != "user":
                    continue
                for f in (m.get("files") or []):
                    if not isinstance(f, dict) or f.get("kind") != "image":
                        continue
                    rel = str(f.get("pngPath") or "")
                    if not rel:
                        continue
                    p = os.path.join(TMP_DIR, os.path.basename(rel))
                    if os.path.isfile(p):
                        card_pngs.append(p)
                        break
                if card_pngs:
                    break
        _STOP_FLAG["on"] = False         # 新一轮开始，清掉上一轮的停止请求
        cfg = config.load()
        cfg["stop_flag"] = _STOP_FLAG
        # 沙盒工具用：把会话信息带上，文件列表里能显示来源对话
        cfg["session_id"] = sid
        cfg["session_title"] = str(sess.get("title") or (text[:24] if was_empty else ""))
        cfg["edit_attachments"] = edit_attachments   # 通用文件编辑可用的上传附件
        if body.get("direct_answer"):
            cfg["direct_answer"] = True   # 用户确认重试：要求模型直接给答案，不再长篇思考
        # 输入框「技能」里手选的技能：把正文临时拼进系统提示，不发消息也带指令
        picked = [str(x) for x in (body.get("skills") or [])][:3]
        picked_bodies = {}
        if picked:
            blocks = []
            full_names = []       # 完整注入的技能，load_skill 不必再返回全文
            budget = 100000        # 系统提示里技能正文的总预算（字符）
            for name in picked:
                skill_body = skills.get_skill_body(name)
                if skill_body:
                    picked_bodies[name] = skill_body
                    limit = min(skills.MAX_INLINE_CHARS, max(0, budget))
                    if limit <= 0:
                        block = ("### 技能：%s\n（本轮手选技能较多，正文未直接展开；"
                                 "请先调用 load_skill 加载本技能完整指令再回答。）" % name)
                    elif len(skill_body) > limit:
                        # 正文过长时只能先给前面部分，并明确告知模型用 load_skill 补齐，
                        # 否则尾部输出规则（格式要求）会整段缺失
                        block = ("### 技能：%s\n%s\n\n（该技能正文较长，以上仅为前 %d 字；"
                                 "需要在输出前调用 load_skill 加载完整指令。）"
                                 % (name, skill_body[:limit], limit))
                        budget -= limit
                    else:
                        block = "### 技能：%s\n%s" % (name, skill_body)
                        budget -= len(skill_body)
                        full_names.append(name)
                    # 附属规则文件（references 等）不在正文里，必须在注入时就告知模型存在
                    res = skills.resource_text(name)
                    if res:
                        block += "\n\n" + res
                    blocks.append(block)
            if blocks:
                cfg["extra_skills"] = "\n\n".join(blocks)
                cfg["extra_skills_full"] = full_names
                blog.log("启用技能：" + "、".join(picked))
        # 只有本轮确实在做角色卡时才启用写卡工具：会话里曾上传过图片、但这次在问别的事
        # （尤其手选了别的技能）时，弱模型很容易误调用写卡工具，把任何提问都变成角色卡
        card_ok = bool(card_pngs) and cfg.get("chat_mode") not in ("chat", "read") and bool(
            _CARD_HINT_TEXT_RE.search(text)
            or _CARD_HINT_RE.search("\n".join(picked + [str(b) for b in picked_bodies.values()])))
        cfg["card_pngs"] = card_pngs if card_ok else []   # write_card_to_image 用：PNG 底图
        if card_pngs and not card_ok:
            blog.log("本轮未涉及角色卡，已禁用写卡工具")
        blog.log("提问 → %s（模型 %s）" % (composed[:40], cfg.get("model", "")))
        try:
            hist_budget = int(cfg.get("history_tokens") or 0)
        except (TypeError, ValueError):
            hist_budget = 0
        # 预留系统提示词（含手选技能正文）与本轮图片的空间，避免只按历史估算仍超出模型上下文。
        # 预算为 0（不限制）时完全跳过，不做无用的系统提示词估算。
        req, was_trimmed = history, False
        if hist_budget > 0:
            try:
                reserve = llm._est_tokens(llm._build_system(cfg)) + 400 + 800 * len(images)
            except Exception:
                reserve = 4000
            req, was_trimmed = _trim_history(history, hist_budget, reserve)
        if was_trimmed:
            kept = len(req) - 1                    # 第一条是提要，不算原文
            blog.log("上下文超出 %d tokens 预算，已省略最早 %d 条消息"
                     % (hist_budget, max(0, len(history) - kept)))
        if images:
            parts = [{"type": "text", "text": composed or "请看我上传的图片。"}]
            parts += [{"type": "image_url", "image_url": {"url": u}} for u in images]
            req = req[:-1] + [{"role": "user", "content": parts}]
        self._sse_start()
        usage = {}

        # 「联网搜索」类技能：不依赖模型是否会发 tool_calls，这里直接检索并注入结果
        if any("web_search" in b for b in picked_bodies.values()):
            self._sse("status", {"text": "正在联网搜索…"})
            try:
                found = search.web_search(text or composed[:200], cfg)
            except Exception as e:
                found = "联网搜索失败：%s" % e
            blog.log("技能联网搜索：" + (text or composed[:40]))
            blog.log("搜索结果：" + found[:160].replace("\n", " "))
            hits = len(re.findall(r"^\[\d+\]", found, re.M))
            # 把真实来源一并带到界面，方便判断是不是真检索
            self._sse("tool", {"name": "联网搜索",
                               "result": "已获取 %d 条实时资料\n\n%s" % (hits, found[:1200])})
            note = (
                "### 实时搜索结果（本轮已联网检索，下面是唯一可信来源）\n"
                "资料已经在手，不要再调用 web_search，直接作答。"
                "优先依据以下资料回答：资料里出现的数字、价格、日期可以直接引用，"
                "并用 [编号] 标注来源、附上链接。资料只覆盖部分问题时，先回答有依据的部分，"
                "再说明哪部分没查到；完全无关时才回答“未检索到”，禁止使用记忆中的旧数据或编造链接。\n\n"
                + found)
            # 紧贴用户消息放一条 system，弱模型也更愿意遵守
            req = req[:-1] + [{"role": "system", "content": note}] + req[-1:]

        files_out = []   # 工具生成的成品文件，随 assistant 消息持久化，刷新后仍能下载

        def _pump(ev, data):
            if ev == "usage":
                usage.update(data or {})
            elif ev == "file":
                files_out.append(data)
            self._sse(ev, data)

        try:
            # 本地模型被卸载过的话，先把它加载回来再生成（Strata 不会按需自载）
            _ensure_local_loaded(cfg, lambda t: self._sse("status", {"text": t}))
            final = llm.chat_stream(req, cfg, _pump)
        except Exception as e:
            import traceback
            blog.log("对话异常：" + traceback.format_exc().strip().splitlines()[-1])
            sys.stderr.write(traceback.format_exc())
            self._sse("error", {"message": str(e)})
            final = ""
        # 兜底：模型没调用工具、但正文里输出了完整角色卡 JSON 时，自动写进图片
        # （本地小模型 function calling 不稳，保证用户照样拿到成品 PNG）
        if final and not files_out and card_ok and "chara_card" in final:
            try:
                from core import cardpng
                obj = cardpng.extract_card_json(final)
                if obj:
                    with open(card_pngs[0], "rb") as f:
                        raw = f.read()
                    d = obj.get("data") or {}
                    book = d.get("character_book") or {}
                    entries = book.get("entries") or []
                    scripts = (d.get("extensions") or {}).get("regex_scripts") or []
                    fp, filename = cardpng.save_card_png(
                        raw, obj, os.path.join(config.DATA_DIR, "tmp"), "v3",
                        str(d.get("name") or "character"))
                    info = {"name": filename, "url": "/api/dl?name=" + urllib.parse.quote(filename),
                            "mime": "image/png", "kind": "card",
                            "char_name": str(d.get("name") or ""),
                            "spec": obj.get("spec") or "",
                            "lore_count": len(entries) if isinstance(entries, list) else 0,
                            "regex_count": len(scripts) if isinstance(scripts, list) else 0}
                    files_out.append(info)
                    self._sse("file", info)
                    blog.log("兜底生成角色卡图片：" + filename)
            except Exception as e:
                blog.log("兜底写卡失败：" + str(e))
        if final:
            msg = {"role": "assistant", "content": final}
            if usage:
                msg["meta"] = usage          # token / 耗时 / 估算费用，随会话一起存
            if files_out:
                msg["files"] = files_out     # 工具成品（角色卡 PNG），刷新后保留下载入口
            old_branch = body.get("branch_old")
            if isinstance(old_branch, dict) and old_branch.get("content"):
                # 重新生成：在已有版本后面累加一个新版本，旧回复连同其后续对话留在原版本里
                variants = old_branch.get("variants")
                if not isinstance(variants, list) or not variants:
                    variants = [{"content": str(old_branch.get("content") or ""),
                                 "meta": old_branch.get("meta"),
                                 "files": old_branch.get("files") or None,
                                 "tail": old_branch.get("tail") or []}]
                else:
                    variants = [dict(v) if isinstance(v, dict) else {} for v in variants]
                    try:
                        act = int(old_branch.get("active") or 0)
                    except (TypeError, ValueError):
                        act = 0
                    if 0 <= act < len(variants):
                        variants[act] = dict(variants[act])
                        variants[act]["content"] = str(old_branch.get("content") or "")
                        variants[act]["meta"] = old_branch.get("meta")
                        variants[act]["files"] = old_branch.get("files") or None
                        variants[act]["tail"] = old_branch.get("tail") or []
                variants.append({"content": final, "meta": usage or None,
                                 "files": files_out or None, "tail": []})
                msg["variants"] = variants
                msg["active"] = len(variants) - 1
            history.append(msg)
        else:
            # 生成失败/没有内容：把被截掉的旧回复和它后面的对话放回去，避免一次失败丢掉整段对话
            ob = body.get("branch_old")
            if isinstance(ob, dict) and ob.get("content"):
                old_msg = {"role": "assistant", "content": str(ob.get("content") or "")}
                if ob.get("meta"):
                    old_msg["meta"] = ob["meta"]
                if ob.get("files"):
                    old_msg["files"] = ob["files"]
                if isinstance(ob.get("variants"), list) and ob["variants"]:
                    old_msg["variants"] = ob["variants"]
                    try:
                        old_msg["active"] = int(ob.get("active") or 0)
                    except (TypeError, ValueError):
                        old_msg["active"] = 0
                history.append(old_msg)
                if isinstance(ob.get("tail"), list):
                    history.extend(ob["tail"])
        is_new = was_empty
        label = text or ((files[0].get("name") if files else "图片"))
        title = label[:24] if is_new else sess.get("title")
        session.save_messages(sid, history, title=title)
        self._sse("done", {"ok": True})


def _msgbox(text, title=APP_NAME):
    """没有控制台（pythonw/打包）时也能把启动失败原因告诉用户。"""
    try:
        ctypes.windll.user32.MessageBoxW(None, str(text), str(title), 0x10)
    except Exception:
        blog.log(str(text))


def _port_in_use(port):
    """先主动探测端口：Windows 下 SO_REUSEADDR 允许重复绑定同一端口，
    只靠 bind 失败判断会漏掉“已有实例在跑”的情况。"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.4)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def start_server():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(
        target=lambda: srv.serve_forever(poll_interval=0.1), daemon=True
    ).start()
    blog.log("本地服务已启动 :%d" % PORT)
    return srv


def main():
    config.ensure_dirs()
    try:
        n = market.install_defaults()
        if n:
            blog.log("已装入 %d 个基础技能" % n)
    except Exception:
        pass
    blog.log("AI对话助手 启动中…")
    if _port_in_use(PORT):
        blog.log("端口 %d 已被占用，退出启动" % PORT)
        _msgbox("端口 %d 已被占用，可能已经有一个「%s」在运行。\n"
                "请先关闭已打开的窗口；如果界面上看不到它，请结束残留进程后重试。" % (PORT, APP_NAME))
        return
    threading.Thread(target=_tmp_cleaner_loop, daemon=True).start()   # 定期清理 data/tmp
    threading.Thread(target=_sandbox_cleaner_loop, daemon=True).start()   # 定期清理文件沙盒
    try:
        srv = start_server()
    except OSError as e:
        blog.log("本地服务启动失败：" + repr(e))
        _msgbox("本地服务启动失败：%s\n端口 %d 可能被其他程序占用，请关闭后重试。" % (e, PORT))
        return
    win_cfg = config.load()
    try:
        win_w = max(820, min(3840, int(win_cfg.get("win_width") or 1100)))
    except Exception:
        win_w = 1100
    try:
        win_h = max(560, min(2160, int(win_cfg.get("win_height") or 760)))
    except Exception:
        win_h = 760
    win_x, win_y, win_w, win_h, win_max, wm_saved = _winmem_plan(
        win_w, win_h, bool(win_cfg.get("win_maximized")))
    api = Api()
    wkw = dict(js_api=api, frameless=True, easy_drag=False,
               width=win_w, height=win_h, min_size=WINMEM_MIN)
    if win_x is not None:
        wkw["x"] = win_x
        wkw["y"] = win_y
    if win_max:
        wkw["maximized"] = True
    window = webview.create_window(APP_NAME, "http://127.0.0.1:%d/" % PORT, **wkw)
    try:
        window.events.loaded += _install_custom_chrome
    except Exception:
        pass
    saved = None
    if wm_saved:
        saved = {"x": win_x, "y": win_y, "w": win_w, "h": win_h, "max": win_max}
        _winmem_reconcile_max(win_max)
    _winmem_attach(window, saved)
    code = 0
    try:
        webview.start(debug=False)
    except Exception as e:
        code = 1
        blog.log("主窗口异常退出：" + repr(e))
    finally:
        _STOP_FLAG["on"] = True
        try:
            api._save_window_state()
        except Exception:
            pass
        # 退出清理：Ollama 卸载请求给 1 秒上限，绝不因为本地服务无响应拖住退出；
        # 再关掉本地服务并释放端口，最后 os._exit 强制结束，避免残留 pythonw/WebView2。
        try:
            ok, msg = _unload_local(config.load(), timeout=1, include_strata=False)
            if ok:
                blog.log("退出时已卸载本地模型：" + msg)
        except Exception:
            pass
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(code)


if __name__ == "__main__":
    main()
