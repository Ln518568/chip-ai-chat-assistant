# -*- coding: utf-8 -*-
import json
import os
import time
import urllib.parse

import requests

from . import perf, search, skills

# 常见模型价格（元 / 百万 tokens：输入, 输出），只用于粗略估算；有本地/未知模型时另行处理
PRICES = [
    ("gpt-4o-mini", 1.1, 4.4), ("gpt-4o", 18, 72), ("gpt-4.1", 14, 56),
    ("o4-mini", 8, 32), ("o3", 8, 32),
    ("claude-3-5-sonnet", 22, 110), ("claude-sonnet-4", 22, 110),
    ("claude-3-5-haiku", 3, 15),
    ("gemini-2.0-flash", 0.7, 3), ("gemini-1.5-pro", 9, 36),
    ("deepseek-reasoner", 4, 16), ("deepseek-chat", 2, 8),
    ("qwen-max", 20, 60), ("qwen-plus", 0.8, 2),
    ("glm-4", 1, 1), ("moonshot", 4, 16), ("kimi", 4, 16),
]


def _est_tokens(text):
    """没有 usage 时按字数粗估：中文约 1 字 1 token，其他约 4 字符 1 token。"""
    text = text or ""
    cjk = sum(1 for ch in text if ord(ch) > 0x2E80)
    return int(cjk + (len(text) - cjk) / 4)


def _cost_of(cfg, pt, ct):
    """返回 (金额元 或 None, 备注)。本地地址视为免费。"""
    if perf.is_local(cfg):
        return 0.0, "本地"
    name = (cfg.get("model") or "").lower()
    for key, pin, pout in PRICES:
        if key in name:
            return (pt * pin + ct * pout) / 1e6, ""
    return None, ""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "联网搜索实时信息。当用户问及最新消息、新闻、价格、文档或任何可能需要实时数据的问题时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "image_search",
            "description": "搜索真实图片。当用户想看图片、照片、示意图、样张（如“给我一张猫的图片”）时使用，返回可直接显示的图片。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "图片内容关键词，如“橘猫 特写”"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "load_skill",
            "description": "加载某个技能的完整指令。当你判断某个技能与当前任务相关时调用，加载后按其正文步骤执行。返回里会附带该技能目录的文件清单。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "技能名称，取自可用技能清单"}
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_skill_file",
            "description": "读取技能文件夹里附带的资源文件（references、templates、assets 等）。load_skill 的返回会列出该技能有哪些文件；需要技能里的输出模板、规则或示例时用它读取。大文件会分页返回并附章节索引，按索引里的 offset 只读当前任务需要的部分，不要逐页通读。同一轮对话里整页读取最多提供 %d 页，超出后只返回章节索引，必须改用 offset+limit≤3000 精确读取或直接作答。" % skills.TURN_PAGES,
            "parameters": {
                "type": "object",
                "properties": {
                    "skill": {"type": "string", "description": "技能名称"},
                    "path": {"type": "string", "description": "技能目录内的相对路径，如 references/prompts.md；传目录名可列出该目录下的文件；留空返回主指令"},
                    "offset": {"type": "integer", "description": "从第几个字符开始读，默认 0；大文件按章节索引跳读时使用"},
                    "limit": {"type": "integer", "description": "本次最多读多少字，默认 7000；不要为了一次读完把 limit 调很大"},
                },
                "required": ["skill", "path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_card_to_image",
            "description": "把生成好的 SillyTavern 角色卡 JSON 写入 PNG 图片，生成可直接下载的角色卡（内嵌 ccv3/chara 数据，CharCraft 可导入）。仅当用户明确要求制作/改写角色卡，或明确要求把角色卡写进图片、用某张图做角色卡时调用；用户只是上传图片、询问图片内容、或在做与角色卡无关的任务时，绝对不要调用本工具。没有本轮图片时会自动复用会话历史里最近上传的照片。必须先按所选技能生成完整角色卡 JSON 再调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "card_json": {"type": "string", "description": "完整角色卡 JSON 文本（V3 或 V2），含 spec/spec_version/data"},
                    "spec": {"type": "string", "enum": ["v3", "v2"], "description": "卡片规格，默认 v3"},
                    "image_index": {"type": "integer", "description": "使用第几张上传的图片，从 0 开始，默认 0"},
                },
                "required": ["card_json"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sandbox_file",
            "description": "在文件沙盒里创建、查看或修改文件：Word(docx)、PPT(pptx)、Excel(xlsx)、Markdown、TXT、CSV、JSON、HTML 及常见代码/配置文件。所有给用户生成或修改的文件都必须用本工具写入沙盒，绝不能写到用户电脑的真实目录。修改已有文件时用 action=edit，原文件保留、改动另存为新版本。完成后提醒用户：文件在沙盒里，点文件卡片上的「另存为」保存到指定位置。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["create", "list", "delete", "edit"],
                               "description": "create=新建文件，list=查看沙盒文件，delete=按 id 删除，edit=修改已有文件（用户上传的附件或沙盒里的文件）"},
                    "name": {"type": "string", "description": "文件名，必须带扩展名，如「季度总结.pptx」。edit 时为新版本文件名"},
                    "kind": {"type": "string", "enum": ["docx", "pptx", "xlsx", "md", "txt", "csv", "json", "html"],
                              "description": "文件格式，与扩展名一致；省略时按文件名后缀判断"},
                    "title": {"type": "string", "description": "文档标题（可选）"},
                    "content": {"type": "string", "description": "create 时：文件内容（docx/pptx 用 Markdown，xlsx 用 Markdown 表格或 CSV，其余为原文）。edit 时：仅在整份重写场景使用，表示改写后的完整内容"},
                    "id": {"type": "string", "description": "delete 时要删除的文件 id；edit 时为沙盒里要修改的文件 id"},
                    "source": {"type": "string", "description": "edit 时：修改来源。'attachment' + attachment_index=用户本轮上传的附件；'sandbox' + id=沙盒里已有的文件。默认 sandbox"},
                    "attachment_index": {"type": "integer", "description": "edit 且 source=attachment 时，用户本轮上传附件的序号（从 0 开始，按用户上传顺序）"},
                    "replacements": {"type": "array", "description": "edit 时：要替换的内容列表 [{\"old\":\"原文\",\"new\":\"新文\",\"all\":false}]。old 必须精确匹配且默认唯一；多处相同需设 all=true 或带更多上下文。不要整篇重写大文件"},
                    "dry_run": {"type": "boolean", "description": "edit 时：true=只预览会改几处与前后片段，不实际生成文件。默认 false"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "local_install",
            "description": "在用户这台 Windows 电脑上通过 winget 安装软件。仅当用户明确要求『现在就装/帮我装给我安装』某个程序时使用；用户只是问『怎么安装XX』时不要用，直接回答步骤。执行前会把完整命令展示给用户确认，用户同意后才真正安装。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "软件名称，如 7zip、VS Code、微信"},
                    "id": {"type": "string", "description": "可选：已知的 winget 包 ID，如 7zip.7zip。填了就直接用，不再搜索"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "local_command",
            "description": "在用户电脑上执行一条本机命令（打开程序、查看版本等）。仅当用户明确要求在本机做某个动作时使用；一般问答不要用。执行前会把命令展示给用户确认，同意后才运行。不要用它读取或修改用户隐私文件，也不要用它创建、写入或修改文件（文件统一走 sandbox_file 沙盒）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "要执行的 Windows 命令，如 start chrome 或 python --version"},
                },
                "required": ["command"],
            },
        },
    },
]

# 对话权限模式（输入框左侧切换）：决定 AI 能用哪些工具、本机命令要不要先问
CHAT_MODES = ("chat", "ask", "read", "auto")
CHAT_MODE_LABELS = {"chat": "仅聊天", "ask": "先询问", "read": "只读", "auto": "自动"}
CHAT_MODE_RULES = {
    "chat": "当前权限模式是「仅聊天」：只能对话，不能生成沙盒文件（sandbox_file）、不能写卡、不能执行任何本机操作。用户要文件或要装软件时，把内容直接放在回复里，或提醒切换到其他权限模式。",
    "ask": "当前权限模式是「先询问」：可以在沙盒里生成文件；执行本机命令或安装软件前系统会先弹窗征求用户同意，用户拒绝就说明情况，不要换命令反复尝试。",
    "read": "当前权限模式是「只读」：只允许只读查询（列目录、查版本、查看沙盒列表等），不能创建/修改/删除文件，不能安装软件，也不能执行会改变系统的命令。需要改动时先给出完整方案，让用户切换权限模式后再做。",
    "auto": "当前权限模式是「自动」：可以直接执行本机命令、可以在沙盒里生成文件；删除、格式化、卸载等高风险操作仍会弹窗确认。",
}


def _tools_for(cfg):
    """按权限模式裁剪工具：不暴露当前模式做不到的工具，避免弱模型反复硬试。"""
    mode = cfg.get("chat_mode") or "ask"
    out = list(TOOLS)
    # 没有角色卡底图（本轮不是在写卡）时，干脆不把写卡工具交给模型：
    # 弱模型看到这个工具会强行把任何提问都写成角色卡
    if not (cfg.get("card_pngs") or []):
        out = [t for t in out if t["function"]["name"] != "write_card_to_image"]
    blocked = set()
    if mode == "chat":
        blocked = {"sandbox_file", "write_card_to_image", "local_install", "local_command"}
    elif mode == "read":
        blocked = {"write_card_to_image", "local_install"}
    return [t for t in out if t["function"]["name"] not in blocked]


def _build_system(cfg):
    parts = [cfg.get("system_prompt") or "你是一个有帮助的 AI 助手。"]
    mode = cfg.get("chat_mode") or "ask"
    registry = skills.registry_text()
    if registry:
        parts.append(registry)
        parts.append("技能可能自带 references、templates 等资源文件：load_skill 的返回会列出文件清单，需要时用 read_skill_file 读取。大文件从第 1 页会得到章节索引，按索引里的 offset 跳读需要的部分，不要逐页通读。同一轮对话里整页读取最多提供 %d 页，超出后只返回章节索引，必须改用 offset+limit≤3000 精确读取或直接作答。" % skills.TURN_PAGES)
    extra = cfg.get("extra_skills")
    if extra:
        parts.append("本轮用户手动启用的技能，请严格按其中的步骤执行：\n\n" + extra)
    if cfg.get("direct_answer"):
        parts.append("上一轮你只输出了思考过程、没有给出正式回答。这次请直接给出最终答案，不要再展示思考过程。")
    parts.append("思考过程请单独输出；思考结束后必须继续给出面向用户的正式回答，不要只输出思考过程而没有正文。")
    prompt_rule = ("当回答的主要内容是可直接复制的提示词、代码、配置或 JSON 时，把最终成品放进一个用 ```text 标记的 Markdown 代码块里，解释说明放在代码块外。")
    if extra:
        # 很多技能明确要求“只输出提示词本身”，不能被通用代码块规则盖掉
        prompt_rule += "但本轮启用的技能对输出格式有明确规定时（如只输出提示词本身、不要代码块或解释），以技能要求为准。"
    parts.append(prompt_rule)
    parts.append("用户想看图片、照片、样张时，调用 image_search 直接取图并展示；不要只罗列网站链接。")
    if mode in ("ask", "auto"):
        parts.append("所有文件类产物（Word/PPT/Excel/文本文件）都必须用 sandbox_file 工具生成到沙盒，绝不能写到用户电脑的真实目录，也不要用 local_command 创建或修改文件。生成完成后告诉用户：文件已在沙盒里，点文件卡片上的「另存为」保存到指定位置。")
        parts.append("用户上传了一个文件并要求修改（改文字、换内容、修正、翻译其中文本等）时，用 sandbox_file 的 action=edit 在原件基础上改：source=attachment 配合 attachment_index 指定上传的附件，或 source=sandbox 配合 id 指定沙盒里已有的文件。用 replacements 给出精确的 old→new 替换对（old 要和原文逐字一致、默认唯一；多处相同设 all=true），不要整份重写大文件；不确定原文时先取自附件正文。编辑产出的是新版本，原文件保留；改完告诉用户到沙盒里预览或另存。")
        parts.append("你可以调用 local_install / local_command 在本机装软件或执行命令。仅在用户明确要求『现在就在这台电脑上做』时使用；用户只是询问方法时正常回答。这类工具执行前一定会把完整命令展示给用户确认，用户不同意就说明情况，不要换命令反复尝试。")
    parts.append(CHAT_MODE_RULES.get(mode, CHAT_MODE_RULES["ask"]))
    return "\n\n".join(parts)


def _sandbox_edit(args, cfg, emit=None):
    """sandbox_file 的 edit 动作：取原文件字节 → fileedit 编辑 → 另存为新版本到沙盒。"""
    from . import blog, sandbox, fileedit

    source = str(args.get("source") or "sandbox").strip().lower()
    raw = None
    orig_name = ""
    kind_hint = ""

    if source == "attachment":
        atts = cfg.get("edit_attachments") or []
        try:
            idx = int(args.get("attachment_index"))
        except (TypeError, ValueError):
            idx = -1
        if idx < 0 or idx >= len(atts):
            return ("没有找到第 %s 个上传附件。本次会话可编辑的附件共 %d 个，"
                    "请用 attachment_index 指定（从 0 开始）。" % (args.get("attachment_index"), len(atts)))
        att = atts[idx]
        path = str(att.get("path") or "")
        if not path or not os.path.isfile(path):
            return "该附件的源文件已不存在，无法编辑。"
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except Exception as e:
            return "读取附件失败：%s" % e
        orig_name = str(att.get("name") or os.path.basename(path))
        kind_hint = os.path.splitext(orig_name)[1].lstrip(".").lower()
    else:
        fid = str(args.get("id") or "").strip()
        if not fid:
            return "edit 沙盒文件需要 id（先用 action=list 查看）。"
        path, entry = sandbox.file_path(fid)
        if not path:
            return "沙盒里没有找到这个 id 的文件。"
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except Exception as e:
            return "读取沙盒文件失败：%s" % e
        orig_name = str(entry.get("name") or os.path.basename(path))
        kind_hint = str(entry.get("ext") or os.path.splitext(orig_name)[1].lstrip(".")).lower()

    if raw is None or len(raw) > fileedit.MAX_BYTES:
        return "文件过大或为空，无法编辑。"

    fname = sandbox.clean_name(args.get("name") or "")
    if not fname:
        base, ext = os.path.splitext(orig_name)
        fname = sandbox.clean_name((base or "文件") + "-改" + (ext or ""))
    kind = str(args.get("kind") or "").strip().lower().lstrip(".") or os.path.splitext(fname)[1].lstrip(".").lower() or kind_hint
    if kind in ("word", "doc"):
        kind = "docx"
    elif kind == "ppt":
        kind = "pptx"
    elif kind in ("excel", "xls"):
        kind = "xlsx"
    elif kind == "markdown":
        kind = "md"
    elif kind == "htm":
        kind = "html"

    dry_run = bool(args.get("dry_run"))
    replacements = args.get("replacements")
    rewrite = args.get("content") if args.get("rewrite") else None
    try:
        result = fileedit.edit_bytes(kind, raw, replacements=replacements,
                                     rewrite=rewrite, dry_run=dry_run)
    except fileedit.EditError as e:
        return "编辑失败：%s" % e
    except Exception as e:
        blog.log("编辑文件失败：" + str(e))
        return "编辑文件失败：%s" % e

    if dry_run:
        return ("预览（未实际生成文件）：\n%s\n\n确认无误后去掉 dry_run 再调用一次。"
                % "\n".join("- " + p for p in result.get("previews", [])[:12]))

    try:
        entry = sandbox.save_file(fname, result["data"],
                                  session_id=cfg.get("session_id", ""),
                                  session_title=cfg.get("session_title", ""))
    except Exception as e:
        blog.log("保存编辑后文件失败：" + str(e))
        return "保存到沙盒失败：%s" % e
    info = sandbox.event_info(entry, cfg)
    if emit:
        emit("file", info)
    change_desc = "；".join(result.get("previews", [])[:3])
    blog.log("编辑文件：%s → %s" % (orig_name, fname))
    return ("已按修改在原件基础上生成新版本：%s（%s）。原文件保留未动。"
            "改动：%s。请告诉用户文件已在沙盒里，点文件卡片上的「另存为」保存。"
            % (entry.get("name"), info.get("type_label"), change_desc or "已完成修改"))


def _execute_tool(name, args, cfg, emit=None):
    if name == "web_search":
        return search.web_search(args.get("query", ""), cfg)
    if name == "image_search":
        return search.image_search(args.get("query", ""))
    if name == "write_card_to_image":
        if (cfg.get("chat_mode") or "ask") in ("chat", "read"):
            return ("当前权限模式不允许生成文件：请直接把角色卡 JSON 给用户，"
                    "或提醒用户把权限模式切换成「先询问」或「自动」。")
        from . import cardpng, config, blog
        paths = cfg.get("card_pngs") or []
        if not paths:
            return "没有可用的图片底图：请先让用户上传一张 PNG/JPG 照片，再调用本工具。"
        try:
            idx = int(args.get("image_index") or 0)
        except (TypeError, ValueError):
            idx = 0
        if idx < 0 or idx >= len(paths):
            idx = 0
        try:
            with open(paths[idx], "rb") as f:
                raw = f.read()
            card = args.get("card_json")
            if isinstance(card, str) and not card.strip().startswith("{"):
                card = card[card.find("{"):card.rfind("}") + 1]
            spec = str(args.get("spec") or "v3").lower()
            out_dir = os.path.join(config.DATA_DIR, "tmp")
            basename = "character"
            try:
                obj = json.loads(card) if isinstance(card, str) else card
                basename = str((obj.get("data") or {}).get("name") or "character")
            except Exception:
                pass
            fp, filename = cardpng.save_card_png(raw, card, out_dir, spec, basename)
            url = "/api/dl?name=" + urllib.parse.quote(filename)
            if emit:
                info = {"name": filename, "url": url, "mime": "image/png"}
                try:
                    obj = cardpng._normalize_card(card)
                    d = obj.get("data") or {}
                    book = d.get("character_book") or {}
                    entries = book.get("entries") or []
                    regex_scripts = (d.get("extensions") or {}).get("regex_scripts") or []
                    info.update({
                        "kind": "card",
                        "char_name": str(d.get("name") or ""),
                        "spec": obj.get("spec") or "",
                        "lore_count": len(entries) if isinstance(entries, list) else 0,
                        "regex_count": len(regex_scripts) if isinstance(regex_scripts, list) else 0,
                    })
                except Exception:
                    pass
                emit("file", info)
            blog.log("角色卡图片已生成：" + filename)
            return ("已把角色卡写入图片，成品已发送给用户（文件名 %s）。"
                    "告诉用户可直接点开下载，不要再输出 JSON 文本。" % filename)
        except Exception as e:
            blog.log("写卡失败：" + str(e))
            return "写入角色卡图片失败：%s" % e
    if name in ("local_install", "local_command"):
        from . import localops
        chat_mode = cfg.get("chat_mode") or "ask"
        if chat_mode == "chat":
            return "当前是「仅聊天」模式，不能执行任何本机操作。"
        if chat_mode == "read":
            if name == "local_install":
                return "当前是「只读」模式，不能安装软件。"
            try:
                plan = localops.plan_command(args.get("command", ""))
            except Exception as e:
                return "本机操作准备失败：%s" % e
            if plan.get("risk") != "low":
                return ("当前是「只读」模式，只能执行只读查询命令（列目录、查版本等），"
                        "不允许执行会修改系统的命令。需要改动时先给用户一份完整方案。")
            return ("（只读模式：只读查询直接执行，无需确认）\n%s" % localops.execute(plan))
        try:
            if name == "local_install":
                plan = localops.plan_install(args.get("query", ""), args.get("id"))
            else:
                plan = localops.plan_command(args.get("command", ""))
        except Exception as e:
            return "本机操作准备失败：%s" % e
        # 先询问 = 每次都问；自动 = 除高风险外免问
        mode = {"ask": "strict", "auto": "allow_all"}.get(chat_mode, "strict")
        if not localops.need_confirm(plan, mode):
            result = localops.execute(plan)
            return ("（当前为%s模式，按权限表免确认直接执行）\n%s"
                    % (localops.MODE_LABELS.get(mode, mode), result))
        cid = localops.request(plan)
        if not emit:
            localops.resolve(cid, False)
            return "当前界面无法弹出确认框，本机操作已取消。"
        emit("confirm", {"id": cid, "title": plan["title"], "reason": plan["reason"],
                         "preview": plan["preview"], "risk": plan["risk"],
                         "kind": plan["kind"]})
        allowed, confirmed, why = localops.wait(cid)
        if not allowed:
            return "用户没有允许这次操作（%s）。不要再尝试，除非用户明确要求。" % why
        return localops.execute(confirmed)
    if name == "sandbox_file":
        from . import blog, docgen, sandbox
        action = str(args.get("action") or "create").strip().lower()
        chat_mode = cfg.get("chat_mode") or "ask"
        if chat_mode in ("chat", "read") and action != "list":
            return ("当前是「%s」模式，不能创建或删除沙盒里的文件。"
                    "需要的话请让用户把权限模式切换成「先询问」或「自动」。"
                    % CHAT_MODE_LABELS.get(chat_mode, chat_mode))
        if action == "list":
            files = sandbox.list_files(cfg)
            if not files:
                return "沙盒目前是空的。"
            # 顺手把文件卡片推到聊天窗口，用户在对话里就能直接另存
            if emit:
                for f in files[:30]:
                    emit("file", sandbox.event_info(f, cfg))
            lines = []
            for f in files[:30]:
                tags = ("，标签：" + "、".join(f.get("tags") or [])) if f.get("tags") else ""
                lines.append("- %s（%s，%.1f KB，%s%s，id=%s）" % (
                    f.get("name"), f.get("type_label"), (f.get("size") or 0) / 1024.0,
                    f.get("retain_text"), tags, f.get("id")))
            more = "" if len(files) <= 30 else "\n（还有 %d 个文件未列出）" % (len(files) - 30)
            return "沙盒里的文件（共 %d 个）：\n%s%s" % (len(files), "\n".join(lines), more)
        if action == "delete":
            fid = str(args.get("id") or "").strip()
            if not fid:
                return "缺少要删除的文件 id，请先用 action=list 查看。"
            return ("已从沙盒删除该文件。" if sandbox.delete_file(fid)
                    else "沙盒里没有找到这个 id 的文件。")
        if action == "edit":
            return _sandbox_edit(args, cfg, emit)
        # create：先归一化格式，再交给 docgen 生成真正的 Office 文件
        fname = sandbox.clean_name(args.get("name") or "")
        kind = str(args.get("kind") or "").strip().lower().lstrip(".")
        if kind in ("word", "doc"):
            kind = "docx"
        elif kind == "ppt":
            kind = "pptx"
        elif kind in ("excel", "xls"):
            kind = "xlsx"
        elif kind == "markdown":
            kind = "md"
        elif kind == "htm":
            kind = "html"
        if not kind:
            kind = os.path.splitext(fname)[1].lstrip(".").lower()
        allowed = ("docx", "pptx", "xlsx", "md", "txt", "csv", "json", "html")
        if kind not in allowed:
            return ("沙盒只支持 docx、pptx、xlsx、md、txt、csv、json、html。"
                    "请改文件名或 kind 后重试。")
        base = os.path.splitext(fname)[0].strip() or "未命名文件"
        fname = base + "." + kind
        content = str(args.get("content") or "")
        if not content.strip():
            return "文件内容为空，请先生成完整内容再调用 sandbox_file。"
        title = str(args.get("title") or "")
        try:
            if kind in ("docx", "pptx", "xlsx"):
                data = docgen.build(kind, title, content)
            else:
                data = content.encode("utf-8")
            entry = sandbox.save_file(fname, data, session_id=cfg.get("session_id", ""),
                                      session_title=cfg.get("session_title", ""))
        except Exception as e:
            blog.log("沙盒生成文件失败：" + str(e))
            return "生成文件失败：%s" % e
        info = sandbox.event_info(entry, cfg)
        if emit:
            emit("file", info)
        return ("已生成到沙盒：%s（%s，约 %.1f KB，%s）。"
                "请告诉用户文件已在沙盒里，点文件卡片上的「另存为」保存到指定位置；"
                "不要输出文件正文，也不要再调用 local_command 写文件。"
                % (entry.get("name"), info.get("type_label"),
                   (entry.get("size") or 0) / 1024.0, info.get("retain_text")))
    if name == "load_skill":
        skill_name = args.get("name", "")
        if not skills.is_enabled(skill_name):
            return "技能「%s」已被用户关闭自动调用，不能使用。" % skill_name
        # 只有本轮确实把完整正文注入系统提示时才不必重复返回；
        # 正文被截断的技能要返回全文，否则输出规则永远拿不到
        full = cfg.get("extra_skills_full") or []
        if skill_name in full:
            res = skills.resource_text(skill_name)
            return ("技能「%s」的完整指令已在本轮系统提示中，无需重复加载。"
                    "请直接按其中步骤执行，并输出正式回答。%s"
                    % (skill_name, ("\n\n" + res) if res else ""))
        body = skills.get_skill_body(skill_name)
        if body is None:
            return "未找到名为「%s」的技能。" % skill_name
        text = ("技能「%s」的指令如下，请严格按步骤执行"
                "（技能对输出格式的要求优先于通用输出规则）：\n\n%s" % (skill_name, body))
        res = skills.resource_text(skill_name)
        if res:
            text += "\n\n" + res
        return text
    if name == "read_skill_file":
        return skills.read_skill_file(args.get("skill") or args.get("name") or "",
                                      args.get("path") or "",
                                      args.get("offset") or 0,
                                      args.get("limit") or 0)
    return "未知工具：%s" % name


def _parse_sse(line):
    if not line.startswith("data:"):
        return None
    payload = line[5:].strip()
    if not payload or payload == "[DONE]":
        return "DONE" if payload == "[DONE]" else None
    try:
        return json.loads(payload)
    except Exception:
        return None


def _iter_lines_closed(resp):
    """包装 iter_lines：正常读完、break 或异常时都关闭响应，避免半开连接累积。"""
    try:
        yield from resp.iter_lines(decode_unicode=False)
    finally:
        try:
            resp.close()
        except Exception:
            pass


def chat_stream(messages, cfg, emit):
    """messages 为完整对话数组；emit(event, data) 推给前端。返回最终 assistant 文本。"""
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": "Bearer " + cfg.get("api_key", ""),
        "Content-Type": "application/json",
    }
    # 只把 role/content 转给接口：历史消息里可能带 images 等仅供界面展示的字段
    working = [{"role": "system", "content": _build_system(cfg)}]
    for m in messages:
        working.append({"role": m.get("role", "user"), "content": m.get("content", "")})
    max_rounds = int(cfg.get("max_rounds") or 8)
    stop_flag = cfg.get("stop_flag") or {"on": False}
    stopped = False
    final_text = ""
    t0 = time.time()
    pt = ct = 0
    got_usage = False
    # 实时速度：第一个 token 之后的生成速度（思考 + 正文都算），每 0.5 秒推一次
    t_first = None          # 首个 token 到达时间（预填充结束）
    gen_tokens = 0.0        # 已生成 token 估算，跨工具轮累计
    prompt_est = 0          # 首轮请求的输入 token 估算，用于算 ppts 预填充速度
    last_speed = 0.0
    speed_samples = []      # 最近 3 秒的 (时间, 累计 token) 样本，用于算当前速度

    def _report():
        """结束时上报耗时与 token；接口没给 usage 就按字数粗估。"""
        p, c = pt, ct
        if not got_usage:
            p = _est_tokens(json.dumps(working, ensure_ascii=False))
            c = _est_tokens(final_text)
        cost, scope = _cost_of(cfg, p, c)
        tok_s = None
        if t_first and gen_tokens >= 8:
            tok_s = round(gen_tokens / max(0.1, time.time() - t_first), 1)
        emit("usage", {
            "prompt": int(p), "completion": int(c), "total": int(p + c),
            "seconds": round(time.time() - t0, 2),
            "cost": cost, "scope": scope, "estimated": not got_usage,
            "tok_s": tok_s,
        })

    # 设置页数字输入被清空时前端会存成 null：这里兜底成默认值，避免整段对话直接报错
    try:
        temp = float(cfg.get("temperature") if cfg.get("temperature") is not None else 0.7)
        if not (0 <= temp <= 2):
            temp = 0.7
    except (TypeError, ValueError):
        temp = 0.7
    try:
        max_tokens = int(cfg.get("max_tokens") or 2048)
    except (TypeError, ValueError):
        max_tokens = 2048
    if max_tokens <= 0:
        max_tokens = 2048

    # 工具按权限模式裁剪；没有角色卡底图时也不把写卡工具交给模型，
    # 弱模型看到这个工具会强行把任何提问都写成角色卡
    tools = _tools_for(cfg)

    # 只思考不落正文时自动重试一次，避免用户反复手点「重试」
    auto_retry_left = 1

    for _round in range(max_rounds):
        if stop_flag.get("on"):
            stopped = True
            break
        payload = {
            "model": cfg.get("model", ""),
            "messages": working,
            "temperature": temp,
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        t_req = time.time()
        try:
            resp = requests.post(url, headers=headers, json=payload, stream=True, timeout=(10, 300))
        except Exception as e:
            emit("error", {"message": "连接失败：%s" % e})
            _report()
            return final_text
        if resp.status_code != 200:
            try:
                detail = resp.json().get("error", {}).get("message", resp.text[:300])
            except Exception:
                detail = resp.text[:300]
            low = str(detail).lower()
            # 纯文本模型收到图片时 Ollama 会返回 500「image input is not supported」，
            # 原样抛给用户看不懂，这里换成可执行的提示
            if "image" in low and ("not supported" in low or "mmproj" in low):
                msg = ("当前模型「%s」不支持图片输入，请切换到支持视觉的模型"
                       "（如 qwen2.5vl、llava、gemma3、minicpm-v）后重新发送。" % (cfg.get("model") or ""))
            else:
                msg = "接口错误(%s)：%s" % (resp.status_code, detail)
            emit("error", {"message": msg})
            resp.close()
            _report()
            return final_text

        content_parts = []
        reasoning_parts = []
        tool_calls = {}
        finish_reason = None

        for raw in _iter_lines_closed(resp):
            if stop_flag.get("on"):
                stopped = True
                break
            # 按 UTF-8 自己解码：Ollama 等接口的 Content-Type 不带 charset，
            # requests 会退回 ISO-8859-1，中文会变成「å...」乱码
            line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else (raw or "")
            obj = _parse_sse(line)
            if obj is None:
                continue
            if obj == "DONE":
                break
            if isinstance(obj, dict) and obj.get("usage"):
                u = obj["usage"]
                pt = int(u.get("prompt_tokens") or pt)
                ct = int(u.get("completion_tokens") or ct)
                got_usage = True
            try:
                delta = obj["choices"][0].get("delta", {})
                if obj["choices"][0].get("finish_reason"):
                    finish_reason = obj["choices"][0]["finish_reason"]
            except Exception:
                continue
            text = delta.get("content")
            reason = delta.get("reasoning_content") or delta.get("reasoning")
            if text:
                content_parts.append(text)
                final_text += text
                emit("delta", {"text": text})
            if reason:
                reasoning_parts.append(reason)
                emit("reasoning", {"text": reason})
            if text or reason:
                if t_first is None:
                    t_first = time.time()
                    try:
                        prompt_est = _est_tokens(json.dumps(working, ensure_ascii=False))
                    except Exception:
                        prompt_est = 0
                for piece in (text, reason):        # 思考也计入生成速度，和主流监控口径一致
                    if piece:
                        cjk = sum(1 for ch in piece if ord(ch) > 0x2E80)
                        gen_tokens += cjk + (len(piece) - cjk) / 4.0
                now = time.time()
                if now - last_speed >= 0.5:
                    last_speed = now
                    gen_sec = max(0.05, now - t_first)
                    # 最近 3 秒滑动平均更接近“当前速度”；开头样本不足时退回累计平均
                    speed_samples.append((now, gen_tokens))
                    while len(speed_samples) > 2 and now - speed_samples[0][0] > 3.0:
                        speed_samples.pop(0)
                    if len(speed_samples) >= 2:
                        win = now - speed_samples[0][0]
                        win_tokens = gen_tokens - speed_samples[0][1]
                        cur_speed = win_tokens / win if win > 0.2 else gen_tokens / gen_sec
                    else:
                        cur_speed = gen_tokens / gen_sec
                    pre_sec = t_first - t_req
                    emit("speed", {
                        "tok_s": round(max(0.0, cur_speed), 1),
                        "avg": round(gen_tokens / gen_sec, 1),
                        "tokens": int(gen_tokens),
                        "seconds": round(gen_sec, 1),
                        "ppts": int(prompt_est / pre_sec) if (prompt_est and pre_sec > 0.05) else None,
                    })
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index", 0)
                slot = tool_calls.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    cur = slot["function"]["name"]
                    # 个别接口会在每个分片重复发完整名称，简单累加会拼出重复名字
                    if not cur:
                        slot["function"]["name"] = fn["name"]
                    elif not cur.endswith(fn["name"]):
                        slot["function"]["name"] = cur + fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]
        resp.close()

        if stopped:
            emit("stopped", {"partial": bool(final_text)})
            break

        if not tool_calls or finish_reason == "stop":
            if reasoning_parts and not content_parts:
                # 只思考、没正文：先自动要求一次，仍不行再交给前端询问用户
                if not final_text and auto_retry_left > 0 and _round < max_rounds - 1 \
                        and not stop_flag.get("on"):
                    auto_retry_left -= 1
                    emit("retry_notice", {"reason": "only_thinking"})
                    working.append({
                        "role": "system",
                        "content": "你刚才只输出了思考过程，没有给出正式回答。"
                                   "请立刻直接输出面向用户的最终答案，不要再输出思考过程。",
                    })
                    continue
                # 思考不能当正式回答存进会话；发信号让前端询问用户是否重试
                if not final_text:
                    final_text = "（本轮模型只输出了思考过程，没有生成正式回答。）"
                emit("need_retry", {"reason": "only_thinking"})
            break

        assistant_msg = {"role": "assistant", "content": "".join(content_parts) or None}
        if tool_calls:
            assistant_msg["tool_calls"] = [tool_calls[k] for k in sorted(tool_calls)]
        working.append(assistant_msg)

        for k in sorted(tool_calls):
            call = tool_calls[k]
            name = call["function"]["name"]
            try:
                args = json.loads(call["function"]["arguments"] or "{}")
            except Exception:
                args = {}
            emit("status", {"text": "正在调用工具：%s" % name})
            from . import blog
            blog.log("工具调用 %s(%s)" % (name, str(args)[:80]))
            result = _execute_tool(name, args, cfg, emit)
            result = str(result if result is not None else "")
            # 单个工具结果设上限，防止一次读入把上下文撑爆
            if len(result) > 120000:
                result = result[:120000] + "\n\n（工具结果过长，已截断）"
            emit("tool", {"name": name, "result": result[:2000]})
            working.append({"role": "tool", "tool_call_id": call["id"], "content": result})
        emit("status", {"text": "整理回答中…"})

    if not final_text and not stopped:
        final_text = "（本轮没有生成回答，可能是工具调用次数已达上限。）"
        emit("need_retry", {"reason": "no_answer"})
    _report()
    return final_text
