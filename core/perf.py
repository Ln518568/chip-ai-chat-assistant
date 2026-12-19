# -*- coding: utf-8 -*-
"""本机实时性能：CPU / 内存（纯 ctypes）+ GPU / 显存（nvidia-smi）。
无第三方依赖；非 Windows 或非本地模型接口时不采集。"""
import ctypes
import os
import re
import subprocess
import time
from urllib.parse import urlparse

_prev_cpu = None
_GPU_CACHE = {"t": 0.0, "v": None}
# DLL 只加载一次：原先每次采样都 WinDLL("kernel32")，2 秒一次会不断触发 LoadLibrary
_K32 = ctypes.WinDLL("kernel32") if os.name == "nt" else None


def is_local(cfg):
    base = str((cfg or {}).get("base_url") or "")
    try:
        host = (urlparse(base).hostname or "").lower()
    except Exception:
        return False
    if host in ("localhost", "::1"):
        return True
    return bool(re.match(r"^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", host))


def _cpu_pct():
    """两次 GetSystemTimes 差值算占用率；首次返回 None。"""
    global _prev_cpu
    if os.name != "nt":
        return None
    try:
        u = _K32
        FT = ctypes.c_ulonglong

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]

        def read(ft):
            return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

        idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
        u.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        now = (read(idle), read(kernel) + read(user))
        prev = _prev_cpu
        _prev_cpu = now
        if not prev:
            return None
        total = now[1] - prev[1]
        busy = total - (now[0] - prev[0])
        if total <= 0:
            return None
        return max(0, min(100, int(round(busy * 100.0 / total))))
    except Exception:
        return None


def _mem():
    """已用 / 总量，单位 GB。Windows GlobalMemoryStatusEx，失败回退 /proc。"""
    if os.name == "nt":
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            st = MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            _K32.GlobalMemoryStatusEx(ctypes.byref(st))
            total = st.ullTotalPhys / (1024 ** 3)
            free = st.ullAvailPhys / (1024 ** 3)
            return round(total - free, 1), round(total, 1)
        except Exception:
            pass
    try:
        info = {}
        for line in open("/proc/meminfo", encoding="utf-8"):
            k, _, v = line.partition(":")
            info[k] = int(v.strip().split()[0])
        total = info["MemTotal"] / (1024 ** 2)
        free = info.get("MemAvailable", info.get("MemFree", 0)) / (1024 ** 2)
        return round(total - free, 1), round(total, 1)
    except Exception:
        return None, None


def _gpu():
    """NVIDIA: nvidia-smi 查询占用率与显存；没有 N 卡返回 None。
    结果缓存 4 秒——前端 2 秒轮询一次，没必要每次都拉起一个 nvidia-smi 进程。"""
    now = time.time()
    if now - _GPU_CACHE["t"] < 4:
        return _GPU_CACHE["v"]
    val = None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if out.returncode == 0 and out.stdout.strip():
            first = out.stdout.strip().splitlines()[0]
            nums = [float(x.strip()) for x in first.split(",")[:3]]
            val = {"util": int(nums[0]), "used": round(nums[1] / 1024, 1),
                   "total": round(nums[2] / 1024, 1)}
    except Exception:
        val = None
    _GPU_CACHE["t"] = now
    _GPU_CACHE["v"] = val
    return val


def snapshot(cfg):
    """返回前端展示用的性能快照；非 Windows 不采集。"""
    if not is_local(cfg) or os.name != "nt":
        return {"local": False}
    used, total = _mem()
    gpu = _gpu()
    return {
        "local": True,
        "cpu": _cpu_pct(),
        "mem_used": used,
        "mem_total": total,
        "gpu": gpu["util"] if gpu else None,
        "vram_used": gpu["used"] if gpu else None,
        "vram_total": gpu["total"] if gpu else None,
        "ts": int(time.time()),
    }


# 预热一次，确保第一次请求就有 CPU 占用率（差值采样需要两个时间点）
_cpu_pct()
