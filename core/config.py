# -*- coding: utf-8 -*-
import json
import os
import sys


def _is_blank_dir(path):
    """目录是否为空，或只带空白模板（settings.json 不存在/内容就是 {}）。"""
    try:
        sp = os.path.join(path, "settings.json")
        if not os.path.isfile(sp):
            with os.scandir(path) as it:
                return next(it, None) is None
        return os.path.getsize(sp) <= 4
    except OSError:
        return False


def _resolve_data_dir(app_dir):
    """确定便携版用户数据根（仅 frozen 使用）：新目录 user\，旧目录 数据\。

    - 只有旧目录：首次启动同盘改名 数据 -> user（不复制、不丢文件）；
    - 改名失败（旧进程占用/杀软锁文件）：本次继续用旧目录，绝不以空库启动，下次启动再试；
    - 新旧都在：user 只是空白模板而旧目录有真实数据时，继续用旧目录；
    - 都不在：新建 user。
    """
    old = os.path.join(app_dir, "数据")
    new = os.path.join(app_dir, "user")
    old_ok, new_ok = os.path.isdir(old), os.path.isdir(new)
    if old_ok and not new_ok:
        try:
            os.rename(old, new)
            return new
        except OSError:
            return old
    if new_ok:
        if old_ok and _is_blank_dir(new) and not _is_blank_dir(old):
            return old
        return new
    try:
        os.makedirs(new, exist_ok=True)
    except OSError:
        return old if old_ok else new
    return new


if getattr(sys, "frozen", False):
    # 单文件便携：<便携根>\AI对话助手.exe + <便携根>\user\（与 exe 平级）
    # v1.4.3 起用户数据根从 数据\ 改为 user\，旧版首次启动自动改名迁移
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
    DATA_DIR = _resolve_data_dir(APP_DIR)
else:
    APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    DATA_DIR = os.path.join(APP_DIR, "data")
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")

DEFAULTS = {
    "provider": "",                  # 接口类型（前端预设），仅用于界面回显
    "profiles": {},                  # 每个接口类型各自保存的 {base_url, api_key, model}
    "base_url": "https://api.deepseek.com/v1",
    "api_key": "",
    "model": "deepseek-chat",
    "system_prompt": "你是一个有帮助的 AI 助手。回答简洁、准确。",
    "temperature": 0.7,
    "max_tokens": 2048,
    "search_provider": "bing",
    "search_api_key": "",
    "market_urls": "",
    "max_rounds": 8,
    "history_tokens": 12000,        # 上下文预算：超出后省略最早对话并附提要；0 = 不限制
                                    # 建议：64k 云端模型 30000–50000，本地 8k/16k 模型 12000 或更低
    "bg_mode": "default",
    "bg_image": "",
    "bg_clarity": 60,
    "bg_frost": 30,
    "panel_alpha": 60,
    "perf_pct_mode": False,  # 顶栏性能显示：False=实际用量(G)，True=百分比
    "ui_scale": 1.0,         # 界面缩放：0.9~1.5
    # 对话权限模式：chat=仅聊天 / ask=先询问 / read=只读 / auto=自动
    # （local_control_mode 是旧版字段，仅用于升级时迁移，不再参与判断）
    "chat_mode": "ask",
    # 本机操作授权：strict=全部弹窗确认 / default=按权限表 / allow_all=除高危外免确认
    "local_control_mode": "default",
    # 文件沙盒：AI 生成的文件只进 data/sandbox；retain_days=0 永不按时间删，
    # max_mb / max_files 是容量配额（0 = 不限制），超出时从最早的文件开始清理
    "sandbox_retain_days": 7,
    "sandbox_max_mb": 500,
    "sandbox_max_files": 200,
    # 窗口几何：退出时保存，下次启动恢复
    "win_width": 1100,
    "win_height": 760,
    "win_maximized": False,
    "conn_width": 860,
    "conn_height": 680,
    "conn_form_width": 520,
    "conn_form_height": 700,
}


def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)


def load():
    ensure_dirs()
    cfg = dict(DEFAULTS)
    if os.path.exists(SETTINGS_PATH):
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
                # 旧版只有 local_control_mode：按最接近的新模式迁移一次
                if "chat_mode" not in data:
                    cfg["chat_mode"] = {"strict": "ask", "allow_all": "auto"}.get(
                        data.get("local_control_mode"), "ask")
        except Exception:
            pass
    for key in ("win_width", "win_height", "conn_width", "conn_height",
                "conn_form_width", "conn_form_height"):
        try:
            cfg[key] = int(cfg[key])
        except Exception:
            cfg[key] = DEFAULTS[key]
    cfg["win_maximized"] = bool(cfg.get("win_maximized"))
    # 配置被手改坏时按最安全的默认授权处理，绝不因此变成「全部允许」
    if cfg.get("local_control_mode") not in ("strict", "default", "allow_all"):
        cfg["local_control_mode"] = "default"
    if cfg.get("chat_mode") not in ("chat", "ask", "read", "auto"):
        cfg["chat_mode"] = "ask"
    return cfg


def save(cfg):
    ensure_dirs()
    merged = dict(DEFAULTS)
    merged.update(cfg or {})
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, SETTINGS_PATH)    # 原子替换，避免写一半崩溃把配置（含密钥）弄坏
    return merged
