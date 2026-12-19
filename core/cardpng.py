# -*- coding: utf-8 -*-
"""把角色卡 JSON 写进 PNG 的 tEXt 文本块（纯标准库，无需 Pillow）。

按 SillyTavern character-card-parser.js write() 规范实现：
- 先删除已有 chara/ccv3 块
- 写 V2: chara，再写 V3: ccv3（双写，兼容客户端预览只认 chara）
- 内容 = UTF-8 JSON 的 base64（tEXt 只保证 Latin-1，base64 安全）
- 读取优先级：ccv3 > chara，key 大小写不敏感
"""
import base64
import binascii
import json
import os
import re
import struct

KEY_V3 = 'ccv3'
KEY_V2 = 'chara'
SIG = b'\x89PNG\r\n\x1a\n'


def _chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', binascii.crc32(kind + data) & 0xffffffff)


def _iter_chunks(raw):
    pos = 8
    while pos + 8 <= len(raw):
        length = struct.unpack_from('>I', raw, pos)[0]
        kind = raw[pos + 4:pos + 8]
        data = raw[pos + 8:pos + 8 + length]
        yield kind, data
        pos += 12 + length
        if kind == b'IEND':
            break


def _normalize_card(card, force_spec=None):
    """接受 JSON 字符串或 dict，返回规范化后的 CharacterCard dict。"""
    if isinstance(card, str):
        card = json.loads(card)
    if not isinstance(card, dict):
        raise ValueError('角色卡必须是 JSON 对象')
    card = dict(card)
    data = card.get('data')
    if not isinstance(data, dict):
        data = {k: v for k, v in card.items() if k not in ('spec', 'spec_version')}
        card['data'] = data
    spec = force_spec or str(card.get('spec') or 'chara_card_v3')
    card['spec'] = spec
    card['spec_version'] = '3.0' if spec == KEY_V3 else '2.0'
    if not str(data.get('name') or '').strip():
        raise ValueError('角色卡缺少 data.name')
    return card


def write_card_to_png(png_bytes, card, spec='v3'):
    """把 card 按 ST 规范写进 PNG（删旧块 → V2 chara → V3 ccv3），返回新 PNG bytes。"""
    png_bytes = bytes(png_bytes or b'')
    if png_bytes[:8] != SIG:
        raise ValueError('底图不是 PNG 格式')

    # 实际写入的卡：按调用方规格决定 spec 顶层字段；两个块都会写
    is_v2 = str(spec).lower() in ('v2', '2', KEY_V2, 'chara_card_v2')
    main_card = _normalize_card(card, 'chara_card_v2' if is_v2 else 'chara_card_v3')

    def _text_chunk(keyword, card_obj):
        payload = base64.b64encode(json.dumps(card_obj, ensure_ascii=False).encode('utf-8')).decode('ascii')
        return _chunk(b'tEXt', (keyword + '\x00' + payload).encode('latin-1'))

    out = bytearray(SIG)
    for kind, data in _iter_chunks(png_bytes):
        if kind == b'tEXt':
            text = data.decode('latin-1', 'ignore')
            key = text.split('\x00', 1)[0].lower() if '\x00' in text else ''
            if key in (KEY_V2, KEY_V3):
                continue   # 删掉旧的角色卡块
        if kind == b'IEND':
            break          # 新块统一插在 IEND 之前
        out += _chunk(kind, data)

    # 先 chara（V2 数据），再 ccv3（V3 数据），都基于同一份卡内容
    v2_card = dict(main_card)
    v2_card['spec'] = 'chara_card_v2'
    v2_card['spec_version'] = '2.0'
    v3_card = dict(main_card)
    v3_card['spec'] = 'chara_card_v3'
    v3_card['spec_version'] = '3.0'
    out += _text_chunk(KEY_V2, v2_card)
    out += _text_chunk(KEY_V3, v3_card)
    out += _chunk(b'IEND', b'')
    return bytes(out)


def save_card_png(png_bytes, card, out_dir, spec='v3', basename='character'):
    """写入并返回 (绝对路径, 文件名)。"""
    os.makedirs(out_dir, exist_ok=True)
    import uuid
    # 角色名由模型生成，可能含路径分隔符/非法字符：清洗后再拼文件名，避免写出 tmp 目录
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', str(basename or 'character')).strip(' .')
    safe = (safe or 'character')[:40].replace(' ', '_')
    name = '%s_%s.png' % (safe, uuid.uuid4().hex[:8])
    fp = os.path.join(out_dir, name)
    with open(fp, 'wb') as f:
        f.write(write_card_to_png(png_bytes, card, spec))
    return fp, name


def extract_card_json(text):
    """从 AI 回复文本里提取角色卡 JSON（兼容 ```json 围栏和前后废话）。"""
    s = str(text or "").strip()
    if not s:
        return None
    candidates = [s]
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", s, re.I):
        candidates.append(m.group(1).strip())
    # 优先找最外层 { ... }（从第一个 { 到最后一个 }），兼容围栏里还有解释文本
    for cand in candidates:
        starts = [i for i, ch in enumerate(cand) if ch == "{"]
        if not starts:
            continue
        for start in (starts[0],) + tuple(reversed(starts[:3])):
            for end in (cand.rfind("}"),):
                if end <= start:
                    continue
                try:
                    obj = json.loads(cand[start:end + 1])
                except Exception:
                    continue
                if isinstance(obj, dict) and isinstance(obj.get("data"), dict) \
                        and str(obj.get("spec") or "").startswith("chara_card"):
                    return obj
    return None


def read_card_from_png(png_bytes):
    """从 PNG 读取内嵌角色卡，优先 ccv3、回退 chara，key 大小写不敏感。"""
    png_bytes = bytes(png_bytes or b'')
    if png_bytes[:8] != SIG:
        return None, None
    found = {}
    for kind, data in _iter_chunks(png_bytes):
        if kind != b'tEXt':
            continue
        text = data.decode('latin-1', 'ignore')
        if '\x00' not in text:
            continue
        keyword, value = text.split('\x00', 1)
        low = keyword.lower()
        if low not in (KEY_V2, KEY_V3):
            continue
        try:
            found[low] = json.loads(base64.b64decode(value).decode('utf-8'))
        except Exception:
            continue
    for key in (KEY_V3, KEY_V2):
        if key in found:
            return found[key], key
    return None, None
