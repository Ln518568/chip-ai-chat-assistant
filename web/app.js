const $ = (id) => document.getElementById(id);
let sessions = [], current = null, skills = [];
let busy = false;
let logSeq = 0, logTimer = null;
/* 当前接口配置要放在最前面：顶栏额度/性能在脚本加载时就会用到 */
let curProvider = 'deepseek';
let curConfig = {};
let profiles = {};

const sidebar = $('sidebar'), sidebarScrim = $('sidebarScrim'), btnMenu = $('btnMenu');
const emptyTpl = $('chatEmpty');

function setSidebar(open) {
  sidebar.classList.toggle('open', open);
  sidebarScrim.hidden = !open;
  btnMenu.setAttribute('aria-expanded', String(open));
}
btnMenu.onclick = () => setSidebar(!sidebar.classList.contains('open'));
sidebarScrim.onclick = () => setSidebar(false);

/* 左侧导航收展：窄图标条 ↔ 图标 + 文字菜单（桌面端；状态记忆） */
const NAV_OPEN_KEY = 'nav_menu_open';
const navToggle = $('navToggle');
function applyNavOpen(on) {
  const body = document.querySelector('.app-body');
  if (body) body.classList.toggle('nav-open', on);
  if (navToggle) {
    navToggle.setAttribute('aria-expanded', String(on));
    navToggle.title = on ? '收起侧边栏菜单' : '展开侧边栏菜单';
    navToggle.setAttribute('aria-label', navToggle.title);
  }
  try { localStorage.setItem(NAV_OPEN_KEY, on ? '1' : '0'); } catch (e) {}
}
let navOpen = false;
try { navOpen = localStorage.getItem(NAV_OPEN_KEY) === '1'; } catch (e) {}
applyNavOpen(navOpen);
if (navToggle) navToggle.onclick = () => {
  navOpen = !navOpen;
  applyNavOpen(navOpen);
};

function bindSuggests(root) {
  root.querySelectorAll('.suggest').forEach(btn => {
    btn.onclick = () => {
      const input = $('input');
      input.value = btn.dataset.prompt || btn.textContent.trim();
      input.dispatchEvent(new Event('input'));
      input.focus();
    };
  });
}

/* ---------- 轻量 Markdown 渲染（纯文本安全转义后格式化） ---------- */
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function inlineFmt(s) {
  return s
    /* 图片先于链接处理，否则 ![](url) 会被当成普通链接 */
    .replace(/!\[([^\]]*)\]\((https?:\/\/[^\s)"']+|data:image\/[a-z+]+;base64,[^\s)"']+|\/api\/img\?[^\s)"']*)\)/gi,
      '<img class="md-img" src="$2" alt="$1" loading="lazy">')
    .replace(/`([^`\n]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[\s(（])\*([^*\n]+)\*/g, '$1<em>$2</em>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer noopener">$1</a>');
}
function renderMarkdown(src) {
  const codes = [];
  let text = String(src || '').replace(/\u0000/g, '');
  text = text.replace(/```([^\n`]*)\n?([\s\S]*?)```/g, (m, lang, code) => {
    const i = codes.length;
    codes.push({ lang: (lang || '').trim(), code: code.replace(/\n$/, '') });
    return '\u0000' + i + '\u0000';
  });

  const lines = escapeHtml(text).split('\n');
  let html = '', list = null, para = [];
  const flushPara = () => { if (para.length) { html += '<p>' + para.join('<br>') + '</p>'; para = []; } };
  const closeList = () => { if (list) { html += '</' + list + '>'; list = null; } };

  lines.forEach(raw => {
    const line = raw.replace(/\s+$/, '');
    const codeAt = line.match(/^\u0000(\d+)\u0000$/);
    if (codeAt) {
      flushPara(); closeList();
      const b = codes[+codeAt[1]];
      html += '<div class="code-block"><div class="code-head"><span>' + escapeHtml(b.lang || 'text') +
        '</span><button class="code-copy" type="button">复制</button></div><pre><code>' +
        escapeHtml(b.code) + '</code></pre></div>';
      return;
    }
    if (!line.trim()) { flushPara(); closeList(); return; }
    /* 单独一行的图片直链 / data URI 也直接显示成图片；
       很多图床链接没有扩展名（如 ...?prompt=cat&image_size=square），按关键词识别 */
    const bare = line.trim();
    const isImg = /^https?:\/\/\S+$/i.test(bare) &&
      (/\.(png|jpe?g|gif|webp|bmp|svg)(\?|$)/i.test(bare) || /(image|img|photo|picture|image_size|format=png)/i.test(bare));
    const isData = /^data:image\/[a-z+]+;base64,\S+$/i.test(bare);
    if (isImg || isData) {
      flushPara(); closeList();
      html += '<p><img class="md-img" src="' + bare + '" alt="" loading="lazy"></p>';
      return;
    }
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) {
      flushPara(); closeList();
      const lv = h[1].length;
      html += '<h' + lv + '>' + inlineFmt(h[2]) + '</h' + lv + '>';
      return;
    }
    if (/^([-*_])\1{2,}$/.test(line.trim())) { flushPara(); closeList(); html += '<hr>'; return; }
    if (/^&gt;\s?/.test(line)) {
      flushPara(); closeList();
      html += '<blockquote>' + inlineFmt(line.replace(/^&gt;\s?/, '')) + '</blockquote>';
      return;
    }
    const ul = line.match(/^\s*[-*+]\s+(.*)$/);
    const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (ul || ol) {
      flushPara();
      const type = ul ? 'ul' : 'ol';
      if (list !== type) { closeList(); html += '<' + type + '>'; list = type; }
      html += '<li>' + inlineFmt((ul || ol)[1]) + '</li>';
      return;
    }
    closeList();
    para.push(inlineFmt(line));
  });
  flushPara(); closeList();
  return html;
}

$('chatScroll').addEventListener('click', e => {
  const btn = e.target.closest('.code-copy');
  if (!btn) return;
  const code = btn.closest('.code-block').querySelector('code').textContent;
  const done = () => { btn.textContent = '已复制'; setTimeout(() => btn.textContent = '复制', 1500); };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(code).then(done).catch(() => {});
  } else {
    const ta = document.createElement('textarea');
    ta.value = code; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); done(); } catch (e) {}
    ta.remove();
  }
});

/* 点击 AI 回复里的图片 → 全屏查看；再点空白或按 Esc 关闭 */
$('chatScroll').addEventListener('click', e => {
  const im = e.target.closest('.msg-body .md-img');
  if (!im) return;
  const view = $('imgView');
  view.querySelector('img').src = im.src;
  view.hidden = false;
});
$('imgView').addEventListener('click', () => { $('imgView').hidden = true; });
/* 图片加载失败（源站失效/超时）就别留个破图占位 */
$('chatScroll').addEventListener('error', e => {
  const t = e.target;
  if (t && t.classList && t.classList.contains('md-img')) t.style.display = 'none';
}, true);
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  if (!$('connMask').hidden) return closeConnEditor();
  if (!$('imgView').hidden) $('imgView').hidden = true;
});

let _ucResolve = null;
function uiConfirm(title, bodyHtml, opts = {}) {
  const buttons = opts.buttons || [{label:opts.okText || "确定", value:true, danger:!!opts.danger}];
  $('ucTitle').textContent = title;
  $('ucBody').innerHTML = bodyHtml;
  const foot = $('ucFoot'); foot.innerHTML = '';
  if (!opts.noCancel) {
    const c = document.createElement('button'); c.className = 'btn ghost'; c.textContent = '取消';
    c.onclick = () => uiConfirmResolve(false); foot.appendChild(c);
  }
  buttons.forEach(b => {
    const el = document.createElement('button');
    el.className = 'btn' + (b.danger ? ' danger' : '') + (b.accent ? ' accent' : '');
    el.textContent = b.label; el.onclick = () => uiConfirmResolve(b.value); foot.appendChild(el);
  });
  $('uiConfirmMask').hidden = false;
  return new Promise(res => { _ucResolve = res; });
}
function uiConfirmResolve(v) {
  $('uiConfirmMask').hidden = true;
  if (_ucResolve) { const r = _ucResolve; _ucResolve = null; r(v); }
}
let _upResolve = null;
function uiPrompt(title, opts = {}) {
  $('upTitle').textContent = title;
  $('upLabel').textContent = opts.label || '';
  $('upInput').value = opts.value || '';
  $('upInput').placeholder = opts.placeholder || '';
  $('upOk').textContent = opts.okText || '确定';
  $('uiPromptMask').hidden = false;
  setTimeout(() => { $('upInput').focus(); $('upInput').select(); }, 50);
  return new Promise(res => { _upResolve = res; });
}
function uiPromptResolve(v) {
  $('uiPromptMask').hidden = true;
  if (_upResolve) {
    const r = _upResolve; _upResolve = null;
    const val = String($('upInput').value || '').trim();
    r(v === false || !val ? null : val); $('upInput').value = '';
  }
}

function api(path, opts) {
  return fetch(path, opts).then(async r => {
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || r.statusText);
    return j;
  });
}
function post(path, body) {
  return api(path, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body||{})});
}
function toast(msg) {
  const t = $('toast'); t.textContent = msg; t.classList.add('show');
  clearTimeout(t._t); t._t = setTimeout(() => t.classList.remove('show'), 2000);
}
function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    return navigator.clipboard.writeText(text).catch(() => copyTextFallback(text));
  }
  copyTextFallback(text);
}
function copyTextFallback(text) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand('copy'); } catch (e) {}
  ta.remove();
}
function setConn(state, text) {
  $('connDot').className = 'dot' + (state ? ' ' + state : '');
  $('connText').textContent = text;
}

/* 顶栏 tok/s：生成中实时刷新（最近 3 秒速度），结束后保留最终值，重启后恢复上次速度 */
let lastSpeed = 0.0;
function paintSpeed(text, title, live) {
  const el = $('speedChip');
  if (!el) return;
  el.textContent = text;
  el.title = title || '';
  el.hidden = false;
  el.classList.toggle('live', !!live);
  el.classList.toggle('idle', !live);
}
function showSpeed(d) {
  const el = $('speedChip');
  if (!el || !d) return;
  const parts = [];
  if (d.tok_s != null) {
    lastSpeed = Number(d.tok_s) || 0;
    parts.push(lastSpeed.toFixed(1) + ' tok/s');
  }
  if (d.ppts) parts.push(d.ppts + ' ppts');
  if (!parts.length) return;
  el.textContent = parts.join(' · ');
  el.title = '实时生成速度：' + lastSpeed.toFixed(1) + ' tok/s'
    + (d.avg != null ? '（平均 ' + Number(d.avg).toFixed(1) + ' tok/s）' : '')
    + (d.ppts ? '，预填充 ' + d.ppts + ' ppts' : '')
    + (d.tokens ? '，已生成约 ' + d.tokens + ' tokens' : '');
  el.hidden = false;
  el.classList.add('live');
  el.classList.remove('idle');
}
function hideSpeed() {
  const el = $('speedChip');
  if (!el) return;
  el.classList.remove('live');
  if (lastSpeed > 0) {
    paintSpeed(lastSpeed.toFixed(1) + ' tok/s',
      '本次生成速度：' + lastSpeed.toFixed(1) + ' tok/s', false);
    try { localStorage.setItem('last_tok_s', String(lastSpeed)); } catch (e) {}
  } else {
    paintSpeed('— tok/s', '生成时实时显示速度', false);
  }
}
function restoreSpeed() {
  const el = $('speedChip');
  if (!el) return;
  let v = 0;
  try { v = parseFloat(localStorage.getItem('last_tok_s') || ''); } catch (e) {}
  if (Number.isFinite(v) && v > 0) {
    lastSpeed = v;
    paintSpeed(v.toFixed(1) + ' tok/s', '最近一次生成速度：' + v.toFixed(1) + ' tok/s', false);
  } else {
    paintSpeed('— tok/s', '生成时实时显示速度', false);
  }
}

/* 顶栏实时性能：仅本地模型接口显示，2 秒刷新一次；按占用率三档着色 */
let perfPctMode = false;
function updatePerfModeUI() {
  const el = $('perfInfo');
  if (el) el.title = perfPctMode
    ? '当前：百分比显示 · 点击切换为实际用量(G)'
    : '当前：实际用量(G) · 点击切换为百分比';
}
function togglePerfMode() {
  perfPctMode = !perfPctMode;
  updatePerfModeUI();
  refreshPerf();
  /* 只持久化显示偏好，不要把设置页里尚未保存的改动顺带提交 */
  if (curConfig && Object.keys(curConfig).length) {
    post('/api/config', Object.assign({}, curConfig, {perf_pct_mode: perfPctMode})).catch(() => {});
  }
}
function perfLevel(pct) {
  if (pct == null) return '';
  if (pct >= 85) return 'crit';
  if (pct >= 60) return 'warn';
  return 'ok';
}
async function refreshPerf() {
  const el = $('perfInfo');
  /* 云端接口没有“电脑性能”可看，直接不请求，省掉每 2 秒一次的轮询开销 */
  if (!isLocalBase(curConfig.base_url || '')) { el.hidden = true; return; }
  try {
    const r = await api('/api/perf');
    if (!r || !r.local) { el.hidden = true; return; }
    const part = [];
    let top = 0;
    const add = (label, pct, text, kind) => {
      const lv = perfLevel(pct);
      if (pct != null) top = Math.max(top, pct);
      part.push('<span class="perf-item"><i class="perf-dot ' + kind + '"></i>' + label +
        ' <b class="pv-' + (lv || 'na') + '">' + text + '</b></span>');
    };
    add('CPU', r.cpu, r.cpu == null ? '—' : r.cpu + '%', 'c');
    const memPct = (r.mem_used != null && r.mem_total) ? Math.round(r.mem_used * 100 / r.mem_total) : null;
    add('内存', memPct, r.mem_used == null ? '—' : (perfPctMode && memPct != null ? memPct + '%' : r.mem_used + (r.mem_total ? '/' + r.mem_total : '') + 'G'), 'm');
    add('GPU', r.gpu, r.gpu == null ? '—' : r.gpu + '%', 'g');
    const vramPct = (r.vram_used != null && r.vram_total) ? Math.round(r.vram_used * 100 / r.vram_total) : null;
    add('显存', vramPct, r.vram_used == null ? '—' : (perfPctMode && vramPct != null ? vramPct + '%' : r.vram_used + (r.vram_total ? '/' + r.vram_total : '') + 'G'), 'v');
    el.innerHTML = part.join('');
    el.className = 'perf-info ' + (top >= 85 ? 'hot' : (top >= 60 ? 'warm' : ''));
    el.hidden = false;
  } catch (e) {
    el.hidden = true;
  }
}
$('perfInfo').onclick = togglePerfMode;
setInterval(refreshPerf, 2000);
updatePerfModeUI();
refreshPerf();

/* 顶栏额度：当前接口 Key 的已用 / 剩余；本地部署的接口不查额度，只显示性能 */
let quotaSeq = 0;
function isLocalBase(base) {
  try {
    const h = new URL(base).hostname.toLowerCase();
    return h === 'localhost' || h === '::1' || /^127\./.test(h) || /^10\./.test(h) ||
      /^192\.168\./.test(h) || /^172\.(1[6-9]|2\d|3[01])\./.test(h);
  } catch (e) { return false; }
}
function fmtQuota(v, type) {
  if (v == null || isNaN(v)) return '—';
  if (type === 'TOKENS') return Math.round(v).toLocaleString('zh-CN');
  return Number(v).toLocaleString('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
}
async function refreshQuota() {
  const el = $('quotaChip');
  if (!el) return;
  const seq = ++quotaSeq;                       // 作废还在路上的旧请求
  /* 本地模型没有计费接口，直接隐藏额度，顶栏只留电脑性能 */
  if (isLocalBase(curConfig.base_url || '')) { el.hidden = true; return; }
  try {
    const r = await api('/api/quota');
    if (seq !== quotaSeq) return;                 // 期间切换了模型，丢弃旧结果
    if (!r || !r.success) { el.hidden = true; return; }
    const type = r.display_type || 'USD';
    const sym = type === 'TOKENS' ? '' : (r.symbol != null ? r.symbol : '$');
    const unit = type === 'TOKENS' ? ' 代币' : '';
    const part = [];
    if (r.used != null) part.push('已用 ' + sym + fmtQuota(r.used, type) + unit);
    if (r.remaining != null) part.push('剩余 ' + sym + fmtQuota(r.remaining, type) + unit);
    if (!part.length) { el.hidden = true; return; }
    el.textContent = part.join(' · ');
    const tip = r.total != null
      ? '总额度 ' + sym + fmtQuota(r.total, type) + unit + '\n'
      : (r.note ? r.note + '\n' : '');
    el.title = tip + '点击刷新';
    el.hidden = false;
  } catch (e) {
    if (seq === quotaSeq) el.hidden = true;
  }
}
$('quotaChip').onclick = () => refreshQuota();
setInterval(refreshQuota, 60000);

document.querySelectorAll('.tab').forEach(btn => btn.onclick = async () => {
  const target = btn.dataset.view;
  const active = document.querySelector('.tab.active');
  /* 设置改了没保存就切走：弹窗提醒，并把保存按钮直接放在弹窗里 */
  if (target !== 'settings' && active && active.dataset.view === 'settings' && settingsDirty) {
    const choice = await uiConfirm('设置尚未保存',
      '你修改了设置但还没有点保存，离开后这些更改不会保存。',
      {noCancel:true, buttons:[
        {label:'保存并离开', value:'save', accent:true},
        {label:'不保存离开', value:'discard', danger:true},
        {label:'取消', value:'cancel'}
      ]});
    if (choice === 'cancel' || choice === false) return;
    if (choice === 'save') {
      try { await saveConfig(); flashSavedNote(); }
      catch (e) { toast('保存失败，已留在设置页：' + (e.message || '')); return; }
    } else if (choice === 'discard') {
      await loadConfig();          // 放弃更改，表单恢复成已保存的值
    }
    clearDirty();
  }
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b === btn));
  document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
  $('view-' + btn.dataset.view).classList.add('active');
  setSidebar(false);
  if (btn.dataset.view === 'skills') loadSkills();
  if (btn.dataset.view === 'sandbox') loadSandbox();
  if (btn.dataset.view === 'settings') loadConnections();
  if (btn.dataset.view === 'logs') startLogs();
  else stopLogs();
});

async function pollLogs() {
  try {
    const r = await api('/api/logs?since=' + logSeq);
    const box = $('logBox');
    r.logs.forEach(x => {
      const d = document.createElement('div'); d.className = 'log-line';
      const cls = /traceback|error|异常|失败|错误/i.test(x.s) ? ' log-err' : (/警告|warn/i.test(x.s) ? ' log-warn' : '');
      d.innerHTML = '<span class="log-time"></span><span></span>';
      d.children[0].textContent = x.t + ' ';
      d.children[1].textContent = x.s;
      if (cls) d.className += cls;
      box.appendChild(d);
    });
    logSeq = r.seq;
    /* 日志 DOM 有上限，避免长时间停留日志页导致节点无限累积 */
    const MAX_LOG_LINES = 500;
    while (box.childElementCount > MAX_LOG_LINES) box.removeChild(box.firstChild);
    box.scrollTop = box.scrollHeight;
  } catch (e) {}
}
function startLogs() { if (logTimer) return; pollLogs(); logTimer = setInterval(pollLogs, 800); }
function stopLogs() { if (logTimer) { clearInterval(logTimer); logTimer = null; } }
$('btnClearLog').onclick = () => { $('logBox').innerHTML = ''; };

async function loadSessions() {
  sessions = await api('/api/sessions');
  const box = $('sessList'); box.innerHTML = '';
  if (!sessions.length) {
    current = await post('/api/sessions/new');
    sessions = [current];
  }
  if (!current || !sessions.find(s => s.id === current.id)) current = sessions[0];
  /* 会话列表条目只有标题/时间，没有消息正文：启动时把当前会话补全，避免默认打开是空白 */
  if (current && !Array.isArray(current.messages)) current = await api('/api/session/' + current.id);
  sessions.forEach(s => {
    const el = document.createElement('div');
    el.className = 'sess' + (s.id === current.id ? ' active' : '');
    el.dataset.id = s.id;
    el.title = s.title || '新对话';
    el.innerHTML = '<span class="sess-title"></span><button class="sess-del" title="删除" aria-label="删除对话">×</button>';
    el.querySelector('.sess-title').textContent = s.title || '新对话';
    el.onclick = () => openSession(s.id);
    el.querySelector('.sess-del').onclick = (e) => { e.stopPropagation(); delSession(s.id); };
    box.appendChild(el);
  });
  renderMessages();
}
function resetComposer() {
  pendingTruncate = null;
  editOriginalText = '';
  editOriginalFilesKey = '';
  if (pendingFiles.length) { pendingFiles.length = 0; renderFileChips(); }
}
function filesKey(arr) {
  return JSON.stringify((arr || []).map(f => f.kind === 'image'
    ? ['i', f.path || f.thumb || '']
    : ['t', f.text || '']));
}
function cancelEdit() {
  if (pendingTruncate == null) return false;
  $('input').value = '';
  $('input').dispatchEvent(new Event('input'));
  resetComposer();
  toast('已取消编辑');
  return true;
}
async function openSession(id) {
  resetComposer();
  current = await api('/api/session/' + id);
  document.querySelectorAll('.sess').forEach(el => el.classList.toggle('active', el.dataset.id === id));
  setSidebar(false);
  renderMessages();
}
async function delSession(id) {
  resetComposer();
  if (!await uiConfirm('删除对话', '确定删除这个对话？<br><span class="hint">删除后无法恢复。</span>', {danger:true, okText:'删除'})) return;
  await post('/api/sessions/delete', {id});
  const idx = sessions.findIndex(s => s.id === id);
  sessions.splice(idx, 1);
  if (!sessions.length) { current = await post('/api/sessions/new'); sessions = [current]; }
  else if (current && current.id === id) current = await api('/api/session/' + sessions[0].id);
  loadSessions();
}
$('btnNew').onclick = async () => {
  resetComposer();
  current = await post('/api/sessions/new');
  sessions.unshift(current);
  loadSessions();
  $('input').focus();
};

function makeMsg(role) {
  const isUser = role === 'user';
  const div = document.createElement('div');
  div.className = 'msg ' + (isUser ? 'user' : 'ai');
  const avatar = isUser
    ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="12" cy="8.2" r="3.2"/><path d="M5.5 19c.6-3.4 3.2-5.2 6.5-5.2s5.9 1.8 6.5 5.2"/></svg>'
    : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><path d="M12 3.5 13.7 9l5.5 1.7-5.5 1.7L12 18l-1.7-5.6L4.8 10.7 10.3 9 12 3.5Z"/></svg>';
  div.innerHTML = '<div class="avatar ' + (isUser ? 'user' : 'ai') + '">' + avatar + '</div>' +
    '<div class="msg-col"><div class="msg-head"><span class="who">' + (isUser ? 'YOU' : 'AI') + '</span></div>' +
    '<div class="msg-body"></div></div>';
  const cp = document.createElement('button');
  cp.type = 'button'; cp.className = 'msg-copy'; cp.textContent = '复制';
  cp.title = '复制这条消息的文字';
  cp.onclick = () => {
    const txt = (div.querySelector('.msg-body').innerText || '').trim();
    if (!txt) return;
    copyText(txt);
    cp.textContent = '已复制';
    setTimeout(() => { cp.textContent = '复制'; }, 1400);
  };
  div.appendChild(cp);
  return div;
}
function fmtUsage(d) {
  const out = [];
  if (d.seconds != null) out.push(Number(d.seconds).toFixed(1) + 's');
  if (d.tok_s != null) out.push(Number(d.tok_s).toFixed(1) + ' tok/s');
  const pre = d.estimated ? '约 ' : '';
  out.push(pre + (d.prompt || 0) + ' 输入');
  out.push(pre + (d.completion || 0) + ' 输出');
  if (d.cost != null) {
    out.push(d.scope === '本地' ? '本地 · 免费'
      : '约 ¥' + (d.cost < 0.01 ? d.cost.toFixed(4) : d.cost.toFixed(3)));
  }
  return out.join(' · ');
}
function addUsage(div, d) {
  const col = div.querySelector('.msg-col');
  let el = col.querySelector('.msg-meta');
  if (!el) { el = document.createElement('div'); el.className = 'msg-meta'; col.appendChild(el); }
  el.textContent = fmtUsage(d);
  /* 顶栏速度保留本次结果，生成结束不消失 */
  if (d.tok_s != null && Number.isFinite(Number(d.tok_s))) {
    lastSpeed = Number(d.tok_s);
    paintSpeed(lastSpeed.toFixed(1) + ' tok/s', '本次生成速度：' + lastSpeed.toFixed(1) + ' tok/s', false);
    try { localStorage.setItem('last_tok_s', String(lastSpeed)); } catch (e) {}
  }
}
/* 消息里的图片缩略（文字上方） */
function addMsgImages(div, list) {
  list = (list || []).filter(Boolean);
  if (!list.length) return;
  const wrap = document.createElement('div');
  wrap.className = 'msg-imgs';
  list.forEach(src => {
    const im = document.createElement('img');
    im.src = src; im.alt = '图片';
    wrap.appendChild(im);
  });
  div.querySelector('.msg-body').before(wrap);
}
function updateChatHead() {
  const msgs = ((current && current.messages) || []).filter(m => m.role !== 'tool');
  $('chatTitle').textContent = (current && current.title) || '新对话';
  $('chatSub').textContent = msgs.length ? (msgs.length + ' 条消息') : '输入消息开始，或试试下方示例';
}
/* 编辑时回填用户真正输入的文字，不带程序拼接的附件说明 */
function rawOf(m) {
  if (m && m.raw !== undefined) return m.raw;
  return String((m && m.content) || '')
    .replace(/\n附件：[^\n]*$/, '')
    .replace(/（附图 \d+ 张）$/, '');
}
/* 截断界面：把第 keep 条消息及其后的气泡、状态行、工具卡片一起移走 */
function truncateDom(keep) {
  const box = $('chatScroll');
  const nodes = [...box.querySelectorAll('.msg')];
  const target = nodes[keep];
  while (box.lastChild && box.lastChild !== target) box.removeChild(box.lastChild);
  if (target) target.remove();
}
function addMsgAction(div, role, idx) {
  if (idx < 0) return;
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'msg-action';
  b.textContent = role === 'user' ? '编辑' : '重新生成';
  b.title = role === 'user'
    ? '修改这条提问并重发；这条及之后的对话会被移除'
    : '用同一条提问重新生成；这条及之后的对话会被移除';
  b.onclick = () => role === 'user' ? editMessage(idx) : regenerateMessage(idx);
  div.appendChild(b);
}
function renderMessages() {
  const box = $('chatScroll');
  const list = ((current && current.messages) || [])
    .map((m, i) => ({m, i}))
    .filter(x => x.m.role !== 'tool');
  box.innerHTML = '';
  updateChatHead();
  chatFileExtra.length = 0;   // 会话记录是唯一来源，重绘时清掉流式期间暂存的文件
  renderChatFiles();
  if (!list.length) {
    box.appendChild(emptyTpl.cloneNode(true));
    bindSuggests(box);
    return;
  }
  list.forEach(({m, i}) => {
    const div = makeMsg(m.role === 'user' ? 'user' : 'ai');
    const body = div.querySelector('.msg-body');
    if (m.role === 'user') body.textContent = m.content || '';
    else body.innerHTML = renderMarkdown(m.content || '');
    if (m.images) addMsgImages(div, m.images);
    if (m.role !== 'user' && Array.isArray(m.files) && m.files.length) {
      const holder = document.createElement('div');
      holder.className = 'msg-files';
      /* 文件卡片放在正文上方：先看到生成的文件，再读说明 */
      div.querySelector('.msg-body').before(holder);
      m.files.forEach(f => addFileResult(holder, f));
    }
    if (m.meta) addUsage(div, m.meta);
    if (m.role !== 'user' && Array.isArray(m.variants) && m.variants.length > 1) {
      const cur = Number(m.active || 0);
      const pager = document.createElement('div');
      pager.className = 'variant-pager';
      pager.innerHTML = '<button type="button" class="vp-btn" data-dir="-1" aria-label="上一个回复">‹</button>' +
        '<span class="vp-num">' + (cur + 1) + ' / ' + m.variants.length + '</span>' +
        '<button type="button" class="vp-btn" data-dir="1" aria-label="下一个回复">›</button>';
      pager.querySelectorAll('.vp-btn').forEach(b => {
        b.onclick = () => switchVariant(i, (cur + Number(b.dataset.dir) + m.variants.length) % m.variants.length);
      });
      div.querySelector('.msg-col').appendChild(pager);
    }
    addMsgAction(div, m.role, i);
    box.appendChild(div);
  });
  box.scrollTop = box.scrollHeight;
}

$('input').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
});
$('input').addEventListener('input', e => {
  e.target.style.height = 'auto';
  e.target.style.height = Math.min(e.target.scrollHeight, 160) + 'px';
});
$('btnSend').onclick = () => send();
$('btnUnload').onclick = async () => {
  if (busy) return toast('请等当前回答完成再卸载模型');
  const btn = $('btnUnload'); btn.disabled = true;
  try {
    const r = await post('/api/unload_model', {});
    toast(r.ok ? ('已卸载模型 ' + (r.model || '') + '，下次对话会重新加载') : (r.message || '卸载失败'));
  } catch (e) { toast('卸载失败：' + (e.message || e)); }
  btn.disabled = false;
};
$('btnStop').onclick = async () => {
  if (!busy) return;
  $('btnStop').disabled = true;
  setConn('busy', '正在停止…');
  try { await post('/api/stop', {}); } catch (e) {}
};
function setBusyUI(on) {
  $('btnSend').hidden = on;
  $('btnStop').hidden = !on;
  $('btnStop').disabled = false;
}

let currentModel = '', modelGroups = [], modelGroup = 'all', modelCurProvider = '';

function providerShort(id) {
  const p = PROVIDERS.find(x => x.id === id);
  return p ? p.name.replace(/（[^）]*）|\([^)]*\)/g, '').trim() : (id === 'current' ? '当前' : id);
}

async function openModelPop() {
  closeSkillPop();
  $('modelPop').hidden = false;
  $('modelPick').setAttribute('aria-expanded', 'true');
  $('modelList').innerHTML = '<div class="mp-empty">检测已连接接口…</div>';
  $('mpFoot').textContent = '';
  try {
    const r = await post('/api/models/all', {});
    modelGroups = r.groups || [];
    modelCurProvider = r.current || '';
    currentModel = r.current_model || '';
    if (modelGroup !== 'all' && !modelGroups.some(g => g.id === modelGroup)) modelGroup = 'all';
    renderModelList();
  } catch (e) {
    $('modelList').innerHTML = '<div class="mp-empty">读取接口失败</div>';
  }
}

function renderModelList() {
  const tabs = $('mpTabs'), list = $('modelList');
  tabs.innerHTML = '';
  const allCount = modelGroups.reduce((n, g) => n + (g.models || []).length, 0);
  const addTab = (id, label, count) => {
    const b = document.createElement('button');
    b.className = 'mp-tab' + (modelGroup === id ? ' active' : '');
    b.innerHTML = '<span></span><i></i>';
    b.querySelector('span').textContent = label;
    b.querySelector('i').textContent = count;
    b.onclick = () => { modelGroup = id; renderModelList(); };
    tabs.appendChild(b);
  };
  addTab('all', '全部', allCount);
  modelGroups.forEach(g => addTab(g.id, providerShort(g.id), (g.models || []).length));

  list.innerHTML = '';
  const shown = modelGroup === 'all' ? modelGroups : modelGroups.filter(g => g.id === modelGroup);
  const items = [];
  shown.forEach(g => (g.models || []).forEach(name => items.push({name, g})));
  if (!items.length) {
    list.innerHTML = '<div class="mp-empty">' + (modelGroups.length
      ? '该接口没有可用模型'
      : '未检测到已连接的接口<br><span class="hint">请先在设置中配置接口地址与 Key</span>') + '</div>';
    $('mpFoot').innerHTML = '<button class="btn ghost" id="mpGoSettings">打开设置</button>';
    $('mpGoSettings').onclick = () => {
      closeModelPop();
      document.querySelector('.tab[data-view="settings"]').click();
    };
    return;
  }
  items.forEach(({name, g}) => {
    const active = name === currentModel && (modelCurProvider === g.id || (g.id === 'current' && !modelCurProvider));
    const b = document.createElement('button');
    b.className = 'mp-item' + (active ? ' active' : '');
    b.setAttribute('role', 'option');
    b.setAttribute('aria-selected', String(active));
    b.innerHTML = '<span class="mp-name"></span><span class="mp-check">✓</span>';
    const nm = b.querySelector('.mp-name');
    nm.textContent = name;
    if (modelGroup === 'all') {
      const src = document.createElement('small');
      src.textContent = providerShort(g.id);
      nm.appendChild(src);
    }
    b.onclick = () => chooseModel(name, g);
    list.appendChild(b);
  });
  $('mpFoot').textContent = '列表来自各接口的 /models；不会自动测试连通性';
}

async function chooseModel(name, g) {
  const active = name === currentModel && (modelCurProvider === g.id || (g.id === 'current' && !modelCurProvider));
  if (active) return closeModelPop();
  try {
    const payload = collectConfig();
    const pid = g.id === 'current' ? (modelCurProvider || 'generic') : g.id;
    const prof = Object.assign({}, profiles[pid] || {}, {base_url: g.base_url, model: name});
    /* 旧配置只把密钥存顶层、没有 profiles 记录时，别把密钥覆盖成空 */
    if (!prof.api_key && (g.id === 'current' || pid === (curConfig.provider || ''))) {
      prof.api_key = curConfig.api_key || '';
    }
    payload.provider = pid;
    payload.base_url = g.base_url;
    payload.api_key = prof.api_key || '';
    payload.model = name;
    payload.profiles = Object.assign({}, profiles, {[pid]: prof});
    await post('/api/config', payload);
    profiles = payload.profiles;
    curProvider = pid;
    curConfig = Object.assign({}, curConfig, {provider:pid, base_url:g.base_url,
      api_key:prof.api_key || '', model:name});
    clearDirty();
    currentModel = name;
    modelCurProvider = pid;
    $('composerModel').textContent = name;
    $('sidebarModel').textContent = name;
    closeModelPop();
    refreshQuota();     // 顶栏额度跟着当前模型走（本地模型会自动隐藏）
    refreshPerf();
    toast('已切换：' + providerShort(pid) + ' · ' + name);
  } catch (e) {
    toast('切换失败：' + (e.message || ''));
  }
}

function closeModelPop() {
  $('modelPop').hidden = true;
  $('modelPick').setAttribute('aria-expanded', 'false');
}
$('modelPick').onclick = e => {
  e.stopPropagation();
  if ($('modelPop').hidden) openModelPop(); else closeModelPop();
};
$('mpRefresh').onclick = e => { e.stopPropagation(); openModelPop(); };
document.addEventListener('click', e => {
  /* 点击后界面重绘会把按钮从 DOM 移除（如切换模型分类），此时 isConnected 为 false，
     不能当成“点到了外面”，否则弹窗会被误关 */
  if (!$('modelPop').hidden && e.target.isConnected && !e.target.closest('.model-pop') && !e.target.closest('#modelPick')) {
    closeModelPop();
  }
  if (!$('skillPop').hidden && e.target.isConnected && !e.target.closest('#skillPop') && !e.target.closest('#skillPick')) {
    closeSkillPop();
  }
  if (!$('modePop').hidden && e.target.isConnected && !e.target.closest('#modePop') && !e.target.closest('#modePick')) {
    closeModePop();
  }
});

/* ---------- 技能调用（输入框左侧「技能」按钮） ---------- */
let skillItems = [];
const activeSkills = new Set();

function renderSkillChips() {
  const box = $('skillChips');
  box.innerHTML = '';
  activeSkills.forEach(name => {
    const c = document.createElement('span');
    c.className = 'skill-chip';
    c.innerHTML = '<span></span><b title="移除">×</b>';
    c.querySelector('span').textContent = name;
    c.querySelector('b').onclick = () => { activeSkills.delete(name); renderSkillChips(); renderSkillList(); };
    box.appendChild(c);
  });
  box.hidden = !activeSkills.size;
}

function renderSkillList() {
  const list = $('skillList');
  list.innerHTML = '';
  if (!skillItems.length) {
    list.innerHTML = '<div class="mp-empty">还没有技能<br><span class="hint">到顶部「技能」标签页导入</span></div>';
    $('skillFoot').textContent = '';
    return;
  }
  skillItems.forEach(it => {
    const on = activeSkills.has(it.name);
    const b = document.createElement('button');
    b.className = 'mp-item sk' + (on ? ' active' : '');
    b.setAttribute('role', 'option');
    b.setAttribute('aria-selected', String(on));
    b.title = it.description || '';
    b.innerHTML = '<span class="mp-name"><span></span><span class="sk-desc"></span></span><span class="mp-check">✓</span>';
    b.querySelector('.mp-name span').textContent = it.name;
    b.querySelector('.sk-desc').textContent = (it.category ? it.category + ' · ' : '') + (it.description || '');
    b.onclick = () => {
      if (activeSkills.has(it.name)) activeSkills.delete(it.name); else activeSkills.add(it.name);
      renderSkillChips(); renderSkillList();
    };
    list.appendChild(b);
  });
  $('skillFoot').textContent = '已选 ' + activeSkills.size + ' 个，随下一条消息发送';
}

async function openSkillPop() {
  closeModelPop();
  $('skillPop').hidden = false;
  $('skillPick').setAttribute('aria-expanded', 'true');
  $('skillList').innerHTML = '<div class="mp-empty">读取技能…</div>';
  try { skillItems = (await api('/api/skills')) || []; } catch (e) { skillItems = []; }
  renderSkillList();
}
function closeSkillPop() {
  $('skillPop').hidden = true;
  $('skillPick').setAttribute('aria-expanded', 'false');
}
$('skillPick').onclick = e => {
  e.stopPropagation();
  if ($('skillPop').hidden) openSkillPop(); else closeSkillPop();
};
$('skillRefresh').onclick = e => { e.stopPropagation(); openSkillPop(); };

/* ---------- 权限模式（输入框工具栏）：仅聊天 / 先询问 / 只读 / 自动 ---------- */
const MODE_ICONS = {
  chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M20 12a7.5 7.5 0 0 1-7.5 7.5H8L4 22v-4.2A7.5 7.5 0 0 1 12.5 4.5 7.5 7.5 0 0 1 20 12Z"/></svg>',
  ask: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3.5 19 6v5.2c0 4.3-2.9 7.6-7 9.3-4.1-1.7-7-5-7-9.3V6l7-2.5Z"/><path d="m9 11.8 2 2 4-4"/></svg>',
  read: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z"/><circle cx="12" cy="12" r="2.8"/></svg>',
  auto: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2.5 4.8 13.4h5.4L11 21.5l8.2-10.9h-5.4L13 2.5Z"/></svg>',
};
const CHAT_MODES = [
  {id:'chat', label:'仅聊天', desc:'仅对话 · 不生成文件、不执行本机操作'},
  {id:'ask', label:'先询问', desc:'执行本机命令前先征求你的同意'},
  {id:'read', label:'只读', desc:'只做只读查询与方案，不做任何修改'},
  {id:'auto', label:'自动', desc:'自动生成沙盒文件并执行命令，高危仍确认'},
];
let chatMode = 'ask';
function chatModeMeta(id) { return CHAT_MODES.find(m => m.id === id) || CHAT_MODES[1]; }
function paintChatMode() {
  const btn = $('modePick');
  if (!btn) return;
  const meta = chatModeMeta(chatMode);
  $('composerMode').textContent = meta.label;
  btn.title = '权限模式：' + meta.label + '（' + meta.desc + '）';
  btn.dataset.mode = chatMode;
}
function renderModeList() {
  const list = $('modeList');
  list.innerHTML = '';
  CHAT_MODES.forEach(m => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'mode-item' + (m.id === chatMode ? ' active' : '');
    b.setAttribute('role', 'option');
    b.setAttribute('aria-selected', String(m.id === chatMode));
    b.innerHTML = '<span class="mode-ico">' + (MODE_ICONS[m.id] || '') + '</span>'
      + '<span class="mode-txt"><b></b><i></i></span><span class="mp-check" aria-hidden="true">✓</span>';
    b.querySelector('b').textContent = m.label;
    b.querySelector('i').textContent = m.desc;
    b.onclick = () => applyChatMode(m.id);
    list.appendChild(b);
  });
}
function openModePop() {
  closeModelPop(); closeSkillPop();
  renderModeList();
  $('modePop').hidden = false;
  $('modePick').setAttribute('aria-expanded', 'true');
}
function closeModePop() {
  const pop = $('modePop');
  if (pop) pop.hidden = true;
  $('modePick').setAttribute('aria-expanded', 'false');
}
async function applyChatMode(id) {
  if (!CHAT_MODES.some(m => m.id === id)) id = 'ask';
  chatMode = id;
  paintChatMode();
  const sel = $('cfgChatMode');
  if (sel) sel.value = id;   // 设置页选择框跟着走，避免之后保存设置时又改回旧模式
  closeModePop();
  try {
    /* 页面刚打开、配置还没拉回来时先补拉，避免把其他设置写回默认值 */
    if (!window.__configLoaded) await loadConfig();
    /* 只改这一项：带完整配置写回，但不用设置页里未保存的编辑 */
    const payload = Object.assign({}, curConfig,
      {provider:curProvider, profiles:profiles, model:currentModel, chat_mode:id});
    await post('/api/config', payload);
    curConfig = Object.assign({}, curConfig, {chat_mode:id});
    toast('权限模式：' + chatModeMeta(id).label);
  } catch (e) {
    toast('保存权限模式失败：' + (e.message || ''));
  }
}
if ($('modePick')) $('modePick').onclick = e => {
  e.stopPropagation();
  if ($('modePop').hidden) openModePop(); else closeModePop();
};

/* ---------- 附件（照片 / 文本文件） ---------- */
const pendingFiles = [];                 // {kind:'image'|'text', name, data|text}
const MAX_IMG = 8 * 1024 * 1024, MAX_TXT = 400 * 1024;

function renderFileChips() {
  const box = $('fileChips');
  box.innerHTML = '';
  pendingFiles.forEach((f, i) => {
    let c;
    if (f.kind === 'image') {
      /* 图片用缩略图预览，悬停右上角出现 × */
      c = document.createElement('span');
      c.className = 'attach-thumb';
      c.title = f.name;
      c.innerHTML = '<img alt=""><b title="移除">×</b>';
      const im = c.querySelector('img');
      im.src = f.data || f.thumb || '';
      im.onerror = () => { im.style.display = 'none'; };   // 很老的消息缩略图已清理时不显示破图
    } else {
      c = document.createElement('span');
      c.className = 'skill-chip file';
      c.innerHTML = '<span></span><b title="移除">×</b>';
      c.querySelector('span').textContent = '文件 · ' + f.name;
    }
    c.querySelector('b').onclick = () => { pendingFiles.splice(i, 1); renderFileChips(); };
    box.appendChild(c);
  });
  box.hidden = !pendingFiles.length;
}

/* 图片先缩到 1400px 内再转 JPEG，避免请求体过大；max 可调小用于生成缩略图
   type 可指定 image/png，用于角色卡写图（PNG 才能嵌 tEXt 卡数据） */
function shrinkImage(file, max = 1400, type = 'image/jpeg') {
  return new Promise(resolve => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      const s = Math.min(1, max / Math.max(img.width, img.height, 1));
      const cv = document.createElement('canvas');
      cv.width = Math.round(img.width * s); cv.height = Math.round(img.height * s);
      cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height);
      URL.revokeObjectURL(url);
      resolve(cv.toDataURL(type, type === 'image/png' ? undefined : (max <= 800 ? 0.72 : 0.85)));
    };
    img.onerror = () => { URL.revokeObjectURL(url); resolve(null); };
    img.src = url;
  });
}

/* 读原始 PNG 字节（保留 tEXt 内嵌角色卡数据，canvas 重绘会丢元数据） */
function readOriginalPng(file) {
  return new Promise(resolve => {
    if (!file || file.type !== 'image/png' || file.size > 8 * 1024 * 1024) return resolve('');
    const r = new FileReader();
    r.onload = () => resolve(String(r.result || ''));
    r.onerror = () => resolve('');
    r.readAsDataURL(file);
  });
}

const TEXT_FILE_RE = /\.(txt|md|markdown|json|csv|log|py|js|ts|html|css|xml|yaml|yml|ini|toml|sql|bat|ps1)$/i;
async function addFiles(files) {
  for (const f of files) {
    if (pendingFiles.length >= 5) { toast('最多添加 5 个附件'); break; }
    if (f.type.startsWith('image/')) {
      if (f.size > MAX_IMG) { toast('图片超过 8MB：' + f.name); continue; }
      const data = await shrinkImage(f);
      const thumb = await shrinkImage(f, 640);
      /* 额外保留一份 PNG 底图供角色卡工具写入（前端 canvas 导出，后端无需图像库） */
      const png = await shrinkImage(f, 1200, 'image/png');
      const original = await readOriginalPng(f);
      if (data) pendingFiles.push({kind: 'image', name: f.name, data, thumb: thumb || data, png, original});
    } else if (TEXT_FILE_RE.test(f.name)) {
      if (f.size > MAX_TXT) { toast('文件超过 400KB：' + f.name); continue; }
      pendingFiles.push({kind: 'text', name: f.name, text: await f.text()});
    } else {
      toast('暂不支持该格式：' + f.name);
    }
  }
  renderFileChips();
}
$('filePickBtn').onclick = e => { e.stopPropagation(); $('fileInput').click(); };
$('fileInput').onchange = async e => {
  await addFiles(Array.from(e.target.files || []));
  e.target.value = '';
};

let pendingTruncate = null;
let editOriginalText = '';
let editOriginalFilesKey = '';

async function send(opts = {}) {
  if (busy) return;
  const reuse = !!opts.reuse;
  const text = reuse ? (opts.text || '') : $('input').value.trim();
  const files = reuse ? (opts.files || []).slice() : pendingFiles.slice();
  const cut = reuse ? opts.truncateCount : pendingTruncate;
  if ((!text && !files.length) || !current) return;
  if (!reuse && pendingTruncate != null
      && $('input').value === editOriginalText
      && filesKey(pendingFiles) === editOriginalFilesKey) {
    resetComposer();
    toast('未做改动，已取消编辑');
    return;
  }
  const picked = opts.skills !== undefined ? opts.skills : Array.from(activeSkills);
  busy = true;
  pendingTruncate = null;
  setBusyUI(true);
  $('chatScroll').querySelectorAll('.msg-action').forEach(b => { b.disabled = true; });
  if (!reuse) {
    $('input').value = ''; $('input').style.height = 'auto';
  }
  setConn('busy', '生成中');
  let needRetry = null;
  const retryBase = (current && current.messages) ? current.messages.length : 0;

  /* 编辑/重新生成：界面和后端历史一起截到这一轮之前 */
  if (cut != null && current.messages) {
    current.messages = current.messages.slice(0, cut);
    truncateDom(cut);
  }

  const box = $('chatScroll');
  const empty = $('chatEmpty'); if (empty) empty.remove();
  const u = makeMsg('user');
  const attNote = files.length ? '附件：' + files.map(f => f.name).join('、') : '';
  u.querySelector('.msg-body').textContent = [text, attNote].filter(Boolean).join('\n');
  addMsgImages(u, files.filter(f => f.kind === 'image').map(f => f.thumb || f.data));
  box.appendChild(u);

  const a = makeMsg('ai');
  a.classList.add('streaming');
  const ab = a.querySelector('.msg-body');
  /* 模型思考过程：生成时展开显示，正式内容开始输出后折叠成一行 */
  let thinkBox = null, thinkText = '', thinkFolded = false, thinkRaf = 0;
  const foldThink = () => {
    if (!thinkBox || thinkFolded) return;
    thinkFolded = true;
    thinkBox.classList.remove('open');
    thinkBox.querySelector('.think-label').textContent = '已深度思考 · ' + thinkText.length + ' 字（点击展开）';
  };
  const addThink = (text) => {
    if (!thinkBox) {
      thinkBox = document.createElement('div');
      thinkBox.className = 'think-box open';
      thinkBox.innerHTML = '<div class="think-head"><span class="think-mark"></span><span class="think-label">思考中…</span></div><div class="think-body"></div>';
      thinkBox.querySelector('.think-head').onclick = () => {
        const open = thinkBox.classList.toggle('open');
        if (open) {
          const body = thinkBox.querySelector('.think-body');
          body.scrollTop = body.scrollHeight;
        }
      };
      a.querySelector('.msg-col').insertBefore(thinkBox, ab);
    }
    thinkText += text || '';
    /* 思考过程同样按帧合并刷新，避免超长思考时逐字重写整段文字 */
    if (!thinkRaf) thinkRaf = requestAnimationFrame(() => {
      thinkRaf = 0;
      if (!thinkBox) return;
      const thinkBody = thinkBox.querySelector('.think-body');
      thinkBody.textContent = thinkText;
      thinkBody.scrollTop = thinkBody.scrollHeight;   // 思考区内部始终跟着最新内容
      if (!thinkFolded) thinkBox.querySelector('.think-label').textContent = '思考中… ' + thinkText.length + ' 字';
      box.scrollTop = box.scrollHeight;
    });
  };
  let trace = null;
  if (picked.length) {
    trace = document.createElement('div');
    trace.className = 'skill-trace';
    trace.textContent = '技能 · ' + picked.join(' · ');
    a.querySelector('.msg-col').insertBefore(trace, ab);
  }
  box.appendChild(a);
  box.scrollTop = box.scrollHeight;
  let answer = '';

  try {
    const payload = {session_id:current.id, message:text, skills:picked};
    if (cut != null) payload.truncateCount = cut;
    if (opts.directAnswer) payload.direct_answer = true;
    if (opts.branchOld) payload.branch_old = opts.branchOld;
    const attachments = [], reuseFiles = [], thumbs = [];
    files.forEach(f => {
      if (f.kind === 'image') {
        thumbs.push(f.thumb || f.data);
        if (f.data) attachments.push({type:'image', name:f.name, data:f.data, png:f.png || '', original:f.original || ''});
        else if (f.path) reuseFiles.push({kind:'image', name:f.name, path:f.path, pngPath:f.pngPath || '', thumb:f.thumb || ''});
      } else if (f.text !== undefined) {
        attachments.push({type:'text', name:f.name, text:f.text});
      }
    });
    if (attachments.length) payload.attachments = attachments;
    if (reuseFiles.length) payload.reuseFiles = reuseFiles;
    if (thumbs.length) payload.imageThumbs = thumbs;
    const res = await fetch('/api/chat', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify(payload)});
    if (!reuse && pendingFiles.length) { pendingFiles.length = 0; renderFileChips(); }
    const reader = res.body.getReader(), decoder = new TextDecoder();
    let buf = '';
    /* 流式输出每来一个字就整段重渲染，长回答会产生上万次 innerHTML 解析，
       导致 WebView2 渲染进程内存和 CPU 持续上涨。这里合并到每帧最多渲染一次。 */
    let paintRaf = 0;
    const paintAnswer = () => {
      if (paintRaf) { cancelAnimationFrame(paintRaf); paintRaf = 0; }
      ab.innerHTML = renderMarkdown(answer);
      box.scrollTop = box.scrollHeight;
    };
    const queuePaint = () => { if (!paintRaf) paintRaf = requestAnimationFrame(paintAnswer); };
    while (true) {
      const {value, done} = await reader.read();
      if (done) break;
      buf += decoder.decode(value, {stream:true});
      let idx;
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        const block = buf.slice(0, idx); buf = buf.slice(idx + 2);
        const ev = (block.match(/^event: (.+)$/m) || [])[1];
        const dt = (block.match(/^data: (.+)$/m) || [])[1];
        if (!ev || !dt) continue;
        let data; try { data = JSON.parse(dt); } catch { continue; }
        if (ev === 'delta') { foldThink(); answer += data.text; queuePaint(); }
        else if (ev === 'reasoning') addThink(data.text);
        else if (ev === 'retry_notice') {
          /* 后端自动重试：收起上一轮思考，重新开始，避免思考区反复堆叠 */
          if (thinkRaf) { cancelAnimationFrame(thinkRaf); thinkRaf = 0; }
          foldThink();
          thinkBox = null; thinkText = ''; thinkFolded = false;
          addStatus(box, '模型只思考未作答，正在自动重试…');
        }
        else if (ev === 'usage') addUsage(a, data);
        else if (ev === 'speed') showSpeed(data);
        else if (ev === 'status') addStatus(box, data.text);
        else if (ev === 'stopped') { setConn('', '已停止'); addStatus(box, '已停止生成，保留已输出的内容'); }
        else if (ev === 'need_retry') needRetry = data;
        else if (ev === 'tool') addTool(box, data.name, data.result);
        else if (ev === 'confirm') {
          /* 本机操作：把后端拼好的完整命令给用户看，点允许才会真正执行 */
          const high = data.risk === 'high';
          const riskHtml = high
            ? '<p class="hint" style="color:#e06c75">高风险命令，请逐字核对后再允许。</p>' : '';
          const bodyHtml = '<p>' + escapeHtml(data.reason || '') + '</p>' + riskHtml
            + (data.kind === 'command'
              ? '<textarea id="localCmdEdit" rows="4" style="width:100%;box-sizing:border-box;resize:vertical">' + escapeHtml(data.preview || '') + '</textarea>'
                + '<p class="hint">可以直接改上面的命令，改完再点允许执行。</p>'
              : '<pre class="tres">' + escapeHtml(data.preview || '') + '</pre>');
          const ok = await uiConfirm(data.title || '需要确认', bodyHtml,
            {okText:'允许执行', danger:high});
          let edited = null;
          if (ok && data.kind === 'command') {
            const el = document.getElementById('localCmdEdit');
            if (el) edited = el.value.trim();
          }
          try { await post('/api/local_confirm', {id:data.id, approved:!!ok, command:edited}); }
          catch(e) { toast('确认提交失败：' + e.message); }
          addStatus(box, ok ? '已允许，正在本机执行…' : '已拒绝本次本机操作');
        }
        else if (ev === 'file') addFileResult(a.querySelector('.msg-col'), data, true);
        else if (ev === 'error') { a.classList.add('error'); answer += '\n[错误] ' + data.message; paintAnswer(); setConn('err','出错'); }
      }
    }
    paintAnswer();       // 收尾补一帧，确保最后一段文字已显示
    hideSpeed();
  } catch (e) {
    a.classList.add('error'); answer += '\n[错误] ' + (e.message || e); ab.innerHTML = renderMarkdown(answer);
    setConn('err', '出错');
    hideSpeed();
  }
  a.classList.remove('streaming');
  if (thinkBox && !thinkFolded) thinkBox.querySelector('.think-label').textContent = '思考完成 · ' + thinkText.length + ' 字';
  if (trace) {
    setTimeout(() => {
      trace.classList.add('out');
      setTimeout(() => trace.remove(), 420);
    }, 900);
  }
  try {
    current = await api('/api/session/' + current.id);
    chatFileExtra.length = 0;   // 已经写进会话记录，暂存清空后统一按记录重画
    renderChatFiles();
    const meta = sessions.find(s => s.id === current.id);
    if (meta && sessions.indexOf(meta) === 0 && current.title) meta.title = current.title;
    loadSessions();
    updateChatHead();
    setConn('', answer ? '就绪' : '已停止');
  } catch (e) {
    setConn('err', '刷新对话失败');
  } finally {
    /* 无论刷新是否成功都要解锁界面，否则一次网络抖动会让输入框永久卡在生成中 */
    busy = false; setBusyUI(false);
    $('chatScroll').querySelectorAll('.msg-action').forEach(b => { b.disabled = false; });
  }
  refreshQuota();

  /* 模型只思考没给答案：询问用户后再重试一次，不擅自重跑 */
  if (needRetry && !opts.directAnswer) {
    const why = needRetry.reason === 'only_thinking' ? '模型只输出了思考过程，没有给出正式回答。' : '模型本轮没有生成回答。';
    const ok = await uiConfirm('没有收到正式回答',
      why + '<br><span class="hint">要再试一次吗？重试会要求模型直接给答案、不再长篇思考，原来的提问和附件会原样带上。</span>',
      {okText:'重试一次'});
    if (ok) {
      send({reuse:true, text:text, files:files, skills:picked,
            truncateCount:retryBase, directAnswer:true});
    }
  }
}

function editMessage(idx) {
  if (busy || !current || !current.messages) return;
  const m = current.messages[idx];
  if (!m || m.role !== 'user') return;
  $('input').value = rawOf(m);
  $('input').dispatchEvent(new Event('input'));
  pendingFiles.length = 0;
  (m.files || []).forEach(f => {
    if (f.kind === 'image') pendingFiles.push({kind:'image', name:f.name || '图片', thumb:f.thumb || '', path:f.path || '', pngPath:f.pngPath || ''});
    else pendingFiles.push({kind:'text', name:f.name || '文件', text:f.text || ''});
  });
  renderFileChips();
  pendingTruncate = idx;
  editOriginalText = String($('input').value);
  editOriginalFilesKey = filesKey(pendingFiles);
  $('input').focus();
  toast('改完发送后，这条及之后的对话会被替换');
}
function regenerateMessage(idx) {
  if (busy || !current || !current.messages) return;
  let i = idx - 1;
  while (i >= 0 && current.messages[i].role !== 'user') i--;
  if (i < 0) return;
  const u = current.messages[i];
  /* 旧回复 + 它后面的对话存成分支，切页时可整条恢复 */
  const old = current.messages[idx] || {};
  const branchOld = {content: old.content || '', meta: old.meta || null,
                     files: old.files || null,
                     tail: current.messages.slice(idx + 1),
                     variants: Array.isArray(old.variants) ? old.variants : [],
                     active: Number(old.active || 0)};
  send({reuse:true, text:rawOf(u), files:u.files || [], truncateCount:i, skills:[],
        branchOld:branchOld});
}
async function switchVariant(idx, active) {
  if (busy || !current) return;
  const r = await post('/api/variant/switch', {session_id:current.id, index:idx, active:active});
  if (!r || r.ok === false) return toast('切换失败：' + ((r && r.message) || ''));
  current = await api('/api/session/' + current.id);
  renderMessages();
  toast('已切换到第 ' + (active + 1) + ' 个回复');
}
function addStatus(box, text) {
  const d = document.createElement('div'); d.className = 'status-line'; d.textContent = text;
  box.appendChild(d); box.scrollTop = box.scrollHeight;
}
const TOOL_LABELS = { web_search: '联网搜索', image_search: '图片搜索', load_skill: '加载技能',
  sandbox_file: '沙盒文件', local_install: '本机安装软件', local_command: '本机执行命令' };
function addTool(box, name, result) {
  if (name === 'write_card_to_image' || name === 'sandbox_file') return;  // 成品文件单独渲染，不展示工具内部回执
  const d = document.createElement('details'); d.className = 'tool-card';
  const sum = document.createElement('summary');
  sum.innerHTML = '<span class="tname"></span><span class="tmeta"></span>';
  sum.querySelector('.tname').textContent = TOOL_LABELS[name] || name;
  sum.querySelector('.tmeta').textContent = TOOL_LABELS[name] ? name : '工具调用';
  const pre = document.createElement('pre'); pre.className = 'tres'; pre.textContent = result;
  d.append(sum, pre);
  box.appendChild(d); box.scrollTop = box.scrollHeight;
}
/* 工具生成的成品文件：显示预览 + 下载按钮，用户直接用 */
function addFileResult(box, data, auto) {
  if (data && data.kind === 'sandbox') return addSandboxCard(box, data, auto);
  const d = document.createElement('div'); d.className = 'file-card';
  const bits = [];
  if (data.char_name) bits.push(data.char_name);
  if (data.lore_count) bits.push('世界书 ' + data.lore_count + ' 条');
  if (data.regex_count) bits.push('正则 ' + data.regex_count + ' 条');
  const hint = data.kind === 'card'
    ? '角色卡 PNG · 已内嵌' + (bits.length ? '：' + bits.join(' · ') : '角色数据')
    : '角色卡 PNG · 已内嵌数据';
  d.innerHTML = '<div class="file-card-head"><span class="file-card-title"></span>'
    + '<button class="btn primary mini" type="button">下载</button></div>'
    + '<img class="file-card-img" alt="角色卡成品预览">'
    + '<div class="file-card-hint"></div>';
  d.querySelector('.file-card-hint').textContent = hint;
  d.querySelector('.file-card-title').textContent = data.name || '成品文件';
  const btn = d.querySelector('button');
  btn.onclick = async () => {
    const fname = data.name || 'file';
    if (window.pywebview && window.pywebview.api && window.pywebview.api.save_card_image) {
      btn.disabled = true;
      try {
        const dest = await window.pywebview.api.save_card_image(fname);
        if (dest) toast('已保存到：' + dest);
      } catch (e) { toast('保存失败：' + (e.message || e)); }
      btn.disabled = false;
    } else {
      const a = document.createElement('a');
      a.href = data.url; a.download = fname; a.click();
    }
  };
  const img = d.querySelector('img');
  const inlineUrl = data.url + (data.url.includes('?') ? '&' : '?') + 'inline=1';
  img.src = inlineUrl;
  img.onerror = () => { img.style.display = 'none'; };
  img.onclick = () => {
    const view = $('imgView');
    view.querySelector('img').src = inlineUrl;
    view.hidden = false;
  };
  box.appendChild(d);
  const scroller = $('chatScroll');
  if (scroller) scroller.scrollTop = scroller.scrollHeight;
}

let marketItems = [], editingSkill = null, creatingSkill = false;

function renderInstalled() {
  const box = $('skillGroups'); box.innerHTML = '';
  if (!skills.length) {
    box.innerHTML = '<div class="empty-note">还没有技能。去「插件市场」一键安装，或点右上角「导入文件夹」。</div>';
    return;
  }
  const groups = {};
  skills.forEach(s => (groups[s.category || '未分类'] ||= []).push(s));
  Object.keys(groups).sort().forEach(cat => {
    const g = document.createElement('div');
    g.innerHTML = '<div class="sgroup-title"></div><div class="sgroup-body"></div>';
    g.querySelector('.sgroup-title').textContent = cat;
    const body = g.querySelector('.sgroup-body');
    groups[cat].forEach(s => {
      const el = document.createElement('div'); el.className = 'skill-item';
      el.innerHTML = '<div class="skill-main"><div class="skill-name"></div><div class="skill-desc"></div></div>'
        + '<div class="skill-actions"><button class="skill-switch" role="switch" aria-checked="true" aria-label="AI 自动调用"></button>'
        + '<button class="mini-btn" data-act="edit">编辑</button>'
        + '<button class="skill-del" title="移除" aria-label="移除技能">×</button></div>';
      el.querySelector('.skill-name').textContent = s.name;
      const fc = Number(s.file_count || 0);
      if (fc > 1) {
        const tag = document.createElement('span');
        tag.className = 'skill-files';
        tag.textContent = fc + ' 文件';
        tag.title = '技能目录共 ' + fc + ' 个文件（含 references、templates 等资源）';
        el.querySelector('.skill-name').appendChild(tag);
      }
      el.querySelector('.skill-desc').textContent = s.description || '（无描述）';
      el.querySelector('.skill-desc').title = s.description || '';
      const sw = el.querySelector('.skill-switch');
      const paint = (on) => {
        sw.classList.toggle('on', on);
        sw.setAttribute('aria-checked', on ? 'true' : 'false');
        sw.title = on ? 'AI 可自动调用，点击关闭' : 'AI 不可自动调用，点击开启';
        el.classList.toggle('off', !on);
      };
      paint(s.enabled !== false);
      sw.onclick = async () => {
        const next = !sw.classList.contains('on');
        paint(next);
        const r = await post('/api/skills/toggle', {name:s.name, enabled:next});
        if (r && r.ok === false) { paint(!next); toast(r.message || '切换失败'); return; }
        s.enabled = next;
      };
      el.querySelector('[data-act="edit"]').onclick = () => openSkillEditor(s.name);
      el.querySelector('.skill-del').onclick = async () => {
        if (!await uiConfirm('移除技能', '确定移除技能「' + escapeHtml(s.name) + '」？<br><span class="hint">技能文件会一并删除。</span>', {danger:true, okText:'移除'})) return;
        await post('/api/skills/delete', {name:s.name}); loadSkills();
      };
      body.appendChild(el);
    });
    box.appendChild(g);
  });
}

async function loadSkills() {
  skills = await api('/api/skills');
  // 顶部标签与「已安装」角标共用同一份数量，避免两处数字对不上
  const n = String(skills.length);
  $('skillCount').textContent = n;
  $('installedCount').textContent = n;
  renderInstalled();
  loadMarket().catch(() => {});
}

let marketSources = [{url: '', name: '内置市场'}], currentMarket = '';

async function loadMarket() {
  const cfg = await api('/api/config');
  const urls = String(cfg.market_urls || '').split('\n').map(s => s.trim()).filter(Boolean);
  marketSources = [{url: '', name: '内置市场'}].concat(urls.map(u => ({
    url: u,
    name: u.replace(/^https?:\/\//i, '').replace(/\/.*$/, '') || u,
  })));
  const sel = $('marketSource');
  sel.innerHTML = '';
  marketSources.forEach(s => {
    const o = document.createElement('option');
    o.value = s.url; o.textContent = s.name; o.title = s.url || '内置插件市场';
    sel.appendChild(o);
  });
  if (!marketSources.some(s => s.url === currentMarket)) currentMarket = '';
  sel.value = currentMarket;
  $('btnRemoveMarket').hidden = !currentMarket;
  await fetchMarketSource(currentMarket);
}

async function fetchMarketSource(url) {
  const grid = $('marketGrid');
  grid.innerHTML = '<div class="empty-note">加载中…</div>';
  if (!url) {
    marketItems = await api('/api/market');
    $('marketCount').textContent = marketItems.length;
    $('marketHint').textContent = '内置插件，一键安装到本地技能库';
    renderMarket();
    return;
  }
  try {
    const data = await api('/api/market/remote?url=' + encodeURIComponent(url));
    marketItems = data.items || [];
    $('marketCount').textContent = marketItems.length;
    $('marketHint').textContent = '来源：' + (data.name || '三方市场') + ' · 安装前请确认可信';
    renderMarket();
  } catch (e) {
    marketItems = [];
    $('marketCount').textContent = '0';
    grid.innerHTML = '<div class="empty-note">市场加载失败：' + escapeHtml(e.message || '无法访问')
      + '<br>请检查清单地址，或在设置中移除该市场。</div>';
  }
}

function renderMarket() {
  const grid = $('marketGrid');
  const q = ($('marketSearch').value || '').trim().toLowerCase();
  const list = marketItems.filter(m =>
    !q || (m.name + ' ' + (m.description || '') + ' ' + (m.category || '')).toLowerCase().includes(q));
  grid.innerHTML = '';
  if (!list.length) { grid.innerHTML = '<div class="empty-note">没有匹配的插件</div>'; return; }
  const groups = {};
  list.forEach(m => (groups[m.category || '未分类'] ||= []).push(m));
  Object.keys(groups).sort().forEach(cat => {
    const sec = document.createElement('div'); sec.className = 'market-group';
    sec.innerHTML = '<div class="sgroup-title"></div><div class="market-cards"></div>';
    sec.querySelector('.sgroup-title').textContent = cat;
    const wrap = sec.querySelector('.market-cards');
    groups[cat].forEach(m => wrap.appendChild(marketCard(m)));
    grid.appendChild(sec);
  });
}

function marketCard(m) {
  const card = document.createElement('article');
  card.className = 'market-card' + (m.installed ? ' is-installed' : '');
  card.innerHTML = '<div class="mc-top"><h4></h4><span class="mc-cat"></span></div>'
    + '<p class="mc-desc"></p>'
    + '<div class="mc-foot"><span class="mc-state"></span><button class="btn mc-btn"></button></div>';
  card.querySelector('h4').textContent = m.name;
  card.querySelector('.mc-cat').textContent = m.category || '未分类';
  card.querySelector('.mc-desc').textContent = m.description || '';
  const btn = card.querySelector('.mc-btn');
  const state = card.querySelector('.mc-state');
  if (m.installed) {
    btn.textContent = '已安装'; btn.disabled = true; state.textContent = '已在技能库';
  } else {
    btn.textContent = '安装'; state.textContent = (m.url || m.content) ? '三方插件' : '官方内置';
    btn.onclick = () => installMarket(m, btn);
  }
  return card;
}

async function installMarket(m, btn) {
  btn.disabled = true; btn.textContent = '安装中…';
  try {
    const r = (m.url || m.content)
      ? await post('/api/market/install_remote', {name:m.name, description:m.description, category:m.category, url:m.url, content:m.content || ''})
      : await post('/api/market/install', {id: m.id});
    if (!r.ok) throw new Error(r.message || '安装失败');
    toast('已安装「' + r.name + '」' + (r.file_count > 1 ? '（含 ' + r.file_count + ' 个文件）' : '')
      + (r.note ? '；' + r.note : ''));
    await loadSkills();
  } catch (e) {
    toast(e.message || '安装失败');
    btn.disabled = false; btn.textContent = '安装';
  }
}

function switchSkillsTab(tab) {
  document.querySelectorAll('#skillSeg .seg-btn').forEach(b => {
    const on = b.dataset.skillsTab === tab;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', String(on));
  });
  $('installedPane').hidden = tab !== 'installed';
  $('marketPane').hidden = tab !== 'market';
}
document.querySelectorAll('#skillSeg .seg-btn').forEach(b => {
  b.onclick = () => switchSkillsTab(b.dataset.skillsTab);
});
$('marketSearch').oninput = renderMarket;
$('marketSource').onchange = () => {
  currentMarket = $('marketSource').value;
  $('btnRemoveMarket').hidden = !currentMarket;
  fetchMarketSource(currentMarket).catch(() => {});
};
$('btnAddMarket').onclick = async () => {
  const url = await uiPrompt('添加三方市场', {
    label: '市场清单地址（JSON）',
    placeholder: 'https://example.com/market.json',
    okText: '添加',
  });
  if (!url) return;
  if (!/^https?:\/\//i.test(url)) return toast('请填写 http/https 地址');
  try {
    const cfg = await api('/api/config');
    const lines = String(cfg.market_urls || '').split('\n').map(s => s.trim()).filter(Boolean);
    if (!lines.includes(url)) lines.push(url);
    await post('/api/config', Object.assign({}, cfg, {market_urls: lines.join('\n')}));
    currentMarket = url;
    toast('已添加市场');
    await loadMarket();
  } catch (e) {
    toast(e.message || '添加失败');
  }
};
$('btnRemoveMarket').onclick = async () => {
  if (!currentMarket) return;
  if (!await uiConfirm('移除市场', '确定移除该三方市场？<br><span class="hint">已安装的技能不受影响。</span>', {danger:true, okText:'移除'})) return;
  try {
    const cfg = await api('/api/config');
    const lines = String(cfg.market_urls || '').split('\n').map(s => s.trim()).filter(Boolean)
      .filter(u => u !== currentMarket);
    await post('/api/config', Object.assign({}, cfg, {market_urls: lines.join('\n')}));
    currentMarket = '';
    toast('已移除市场');
    await loadMarket();
  } catch (e) {
    toast(e.message || '移除失败');
  }
};

function fillCategorySelect(current) {
  const sel = $('seCat');
  const cats = new Set(['未分类']);
  (skills || []).forEach(s => { if (s.category) cats.add(s.category); });
  (marketItems || []).forEach(m => { if (m.category) cats.add(m.category); });
  if (current) cats.add(current);
  sel.innerHTML = '';
  [...cats].sort((a, b) => a.localeCompare(b, 'zh-CN')).forEach(c => {
    const o = document.createElement('option');
    o.value = c; o.textContent = c;
    sel.appendChild(o);
  });
  const add = document.createElement('option');
  add.value = '__new__'; add.textContent = '＋ 新建分类…';
  sel.appendChild(add);
  sel.value = current || '未分类';
  sel.dataset.prev = sel.value;
}
$('seCat').addEventListener('change', async () => {
  const sel = $('seCat');
  if (sel.value !== '__new__') { sel.dataset.prev = sel.value; return; }
  const name = await uiPrompt('新建分类', {label: '分类名称', placeholder: '例如：写作', okText: '添加'});
  if (!name) { sel.value = sel.dataset.prev || '未分类'; return; }
  const exists = [...sel.options].find(o => o.value === name);
  if (exists) { sel.value = name; sel.dataset.prev = name; return; }
  const o = document.createElement('option');
  o.value = name; o.textContent = name;
  sel.insertBefore(o, sel.lastElementChild);
  sel.value = name; sel.dataset.prev = name;
});

function openSkillNew() {
  creatingSkill = true;
  editingSkill = null;
  $('seTitle').textContent = '新建技能';
  $('seName').value = '';
  fillCategorySelect('');
  $('seDesc').value = '';
  $('seBody').value = '# 新技能\n\n## 适用场景\n\n描述何时使用该技能。\n\n## 步骤\n\n1. 第一步\n2. 第二步\n';
  $('seFiles').hidden = true;
  $('skillEditorMask').hidden = false;
  $('seName').focus();
}
$('btnSkillNew').onclick = () => openSkillNew();

async function openSkillEditor(name) {
  try {
    const d = await api('/api/skills/detail?name=' + encodeURIComponent(name));
    creatingSkill = false;
    editingSkill = d;
    $('seTitle').textContent = '编辑技能 · ' + d.name;
    $('seName').value = d.name;
    fillCategorySelect(d.category || '');
    $('seDesc').value = d.description || '';
    $('seBody').value = d.body || '';
    const files = d.files || [];
    const sf = $('seFiles');
    sf.hidden = false;
    if (files.length) {
      sf.textContent = '该技能目录还附带 ' + files.length + ' 个资源文件（references/templates 等），编辑正文不会删除它们；AI 需要时可通过 read_skill_file 读取。';
    } else {
      sf.textContent = '该技能只有 SKILL.md，没有附带资源文件。原技能如果带 references、templates 等文件，请用「导入文件夹」或「导入 ZIP」重新导入覆盖。';
    }
    $('skillEditorMask').hidden = false;
    $('seDesc').focus();
  } catch (e) {
    toast('读取技能失败');
  }
}
function closeSkillEditor() {
  $('skillEditorMask').hidden = true;
  editingSkill = null;
  creatingSkill = false;
}
$('seSave').onclick = async () => {
  if (!creatingSkill && !editingSkill) return;
  const name = $('seName').value.trim();
  if (!name) return toast('请填写技能名称');
  if (creatingSkill && skills.some(s => s.name === name)) return toast('已存在同名技能');
  const btn = $('seSave');
  btn.disabled = true;
  try {
    const r = await post('/api/skills/save', {
      old_name: creatingSkill ? '' : editingSkill.name,
      name,
      description: $('seDesc').value.trim(),
      category: $('seCat').value === '__new__' ? '未分类' : ($('seCat').value.trim() || '未分类'),
      body: $('seBody').value,
    });
    if (!r.ok) throw new Error(r.message || '保存失败');
    closeSkillEditor();
    toast('技能已保存');
    loadSkills();
  } catch (e) {
    toast(e.message || '保存失败');
  } finally {
    btn.disabled = false;
  }
};
$('seBody').addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
    e.preventDefault();
    $('seSave').click();
  }
});

function renderImportPreview(items, emptyText) {
  const box = $('importPreview'); box.hidden = false;
  box.innerHTML = '<h3>识别到 ' + items.length + ' 个技能（已自动分类，勾选后导入）</h3>';
  if (!items.length) {
    box.innerHTML += '<div class="empty-note">' + emptyText + '</div>';
  }
  items.forEach((it, i) => {
    const row = document.createElement('div'); row.className = 'imp-item';
    row.innerHTML = '<input type="checkbox" checked><span class="imp-cat"></span><span class="imp-name"></span><span class="imp-desc"></span><span class="imp-count"></span>';
    row.querySelector('.imp-cat').textContent = it.category;
    row.querySelector('.imp-name').textContent = it.name;
    row.querySelector('.imp-desc').textContent = it.description;
    const n = Number(it.file_count || 0);
    row.querySelector('.imp-count').textContent = n > 1 ? n + ' 个文件' : '仅 SKILL.md';
    row.querySelector('.imp-count').title = n > 1
      ? '会导入整个技能文件夹（含 references、templates 等资源）'
      : '只有 SKILL.md；如果原技能还带资源文件，请改用「导入文件夹」或「导入 ZIP」';
    row.dataset.i = i; box.appendChild(row);
  });
  const act = document.createElement('div'); act.className = 'imp-act';
  act.innerHTML = '<button class="btn primary" id="impGo">导入选中</button><button class="btn" id="impCancel">取消</button>';
  box.appendChild(act);
  $('impGo').onclick = async () => {
    const picked = [...box.querySelectorAll('.imp-item')].filter(r => r.querySelector('input').checked).map(r => items[+r.dataset.i]);
    if (!picked.length) return toast('没有选中技能');
    const r = await post('/api/import/confirm', {items:picked, mode:'overwrite'});
    box.hidden = true;
    const bad = (r.failed || []).length;
    toast(bad ? ('已导入 ' + r.imported.length + ' 个技能，' + bad + ' 个失败') : ('已导入 ' + r.imported.length + ' 个技能'));
    if (bad) console.warn('技能导入失败：', r.failed);
    loadSkills();
  };
  $('impCancel').onclick = () => { box.hidden = true; };
}

$('btnImport').onclick = async () => {
  if (!window.pywebview || !window.pywebview.api) return toast('请在程序内使用导入功能');
  const path = await window.pywebview.api.pick_folder();
  if (!path) return;
  toast('正在扫描…');
  const items = await post('/api/import/scan', {path});
  renderImportPreview(items, '该文件夹下没找到含 SKILL.md 的子文件夹');
};

$('btnImportZip').onclick = async () => {
  if (!window.pywebview || !window.pywebview.api) return toast('请在程序内使用导入功能');
  const path = await window.pywebview.api.pick_zip();
  if (!path) return;
  toast('正在解压扫描…');
  const r = await post('/api/import/scan_zip', {path});
  if (!r.ok) return toast(r.message || 'ZIP 解压失败');
  renderImportPreview(r.items || [], '这个 ZIP 里没找到含 SKILL.md 的技能文件夹');
};

$('btnImportFile').onclick = async () => {
  if (!window.pywebview || !window.pywebview.api) return toast('请在程序内使用导入功能');
  const path = await window.pywebview.api.pick_md();
  if (!path) return;
  toast('正在扫描…');
  const r = await post('/api/import/scan_file', {path});
  if (!r.ok) return toast(r.message || '文件扫描失败');
  renderImportPreview(r.items || [], '这个文件没识别到技能内容');
};

/* ---------- 接口类型预设 ---------- */
const PROVIDERS = [
  {id:'generic', name:'通用（兼容 OpenAI / LM Studio / LiteLLM 等）', base:'', key:'sk-...',
   models:[], tip:'任何兼容 OpenAI 的网关都能填，例如 LM Studio、LiteLLM、One-API'},
  {id:'deepseek', name:'DeepSeek', base:'https://api.deepseek.com/v1', key:'sk-...',
   models:['deepseek-chat','deepseek-reasoner'], tip:'密钥在 platform.deepseek.com 申请'},
  {id:'openai', name:'OpenAI', base:'https://api.openai.com/v1', key:'sk-...',
   models:['gpt-4o','gpt-4o-mini','gpt-4.1','o3-mini'], tip:'需要海外网络，密钥在 platform.openai.com 申请'},
  {id:'openrouter', name:'OpenRouter', base:'https://openrouter.ai/api/v1', key:'sk-or-...',
   models:['openai/gpt-4o','anthropic/claude-sonnet-4','google/gemini-2.5-pro','deepseek/deepseek-chat'],
   tip:'一个 Key 调多家模型，密钥在 openrouter.ai/keys 申请'},
  {id:'moonshot', name:'月之暗面 Kimi', base:'https://api.moonshot.cn/v1', key:'sk-...',
   models:['kimi-k2-0711-preview','moonshot-v1-32k'], tip:'密钥在 platform.moonshot.cn 申请'},
  {id:'zhipu', name:'智谱 GLM', base:'https://open.bigmodel.cn/api/paas/v4', key:'...',
   models:['glm-4-plus','glm-4-flash','glm-4-air'], tip:'密钥在 open.bigmodel.cn 申请'},
  {id:'dashscope', name:'阿里云百炼（通义千问）', base:'https://dashscope.aliyuncs.com/compatible-mode/v1', key:'sk-...',
   models:['qwen-max','qwen-plus','qwen-turbo'], tip:'在阿里云百炼控制台开通并获取 Key'},
  {id:'siliconflow', name:'硅基流动 SiliconFlow', base:'https://api.siliconflow.cn/v1', key:'sk-...',
   models:['deepseek-ai/DeepSeek-V3','Qwen/Qwen2.5-72B-Instruct'], tip:'国内可直连，siliconflow.cn 注册获取 Key'},
  {id:'volces', name:'火山方舟（豆包）', base:'https://ark.cn-beijing.volces.com/api/v3', key:'...',
   models:[], tip:'模型名要填控制台里的「接入点 ID」，形如 ep-2024xxxx'},
  {id:'hunyuan', name:'腾讯混元', base:'https://api.hunyuan.cloud.tencent.com/v1', key:'sk-...',
   models:['hunyuan-turbos-latest','hunyuan-lite'], tip:'在腾讯云混元控制台开通并获取 Key'},
  {id:'groq', name:'Groq', base:'https://api.groq.com/openai/v1', key:'gsk_...',
   models:['llama-3.3-70b-versatile','mixtral-8x7b-32768'], tip:'需要海外网络，console.groq.com 申请'},
  {id:'together', name:'Together AI', base:'https://api.together.xyz/v1', key:'...',
   models:['meta-llama/Llama-3.3-70B-Instruct-Turbo'], tip:'海外聚合平台，api.together.xyz 申请'},
  {id:'mistral', name:'Mistral AI', base:'https://api.mistral.ai/v1', key:'...',
   models:['mistral-large-latest','mistral-small-latest'], tip:'console.mistral.ai 申请'},
  {id:'xai', name:'xAI Grok', base:'https://api.x.ai/v1', key:'xai-...',
   models:['grok-3','grok-2-1212'], tip:'console.x.ai 申请'},
  {id:'ollama', name:'Ollama（本地）', base:'http://127.0.0.1:11434/v1', key:'本地程序无需密钥',
   models:['qwen2.5:7b','llama3.1:8b'], tip:'先启动 ollama serve，地址就是本机 11434 端口'},
  {id:'lmstudio', name:'LM Studio（本地）', base:'http://127.0.0.1:1234/v1', key:'本地程序无需密钥',
   models:[], tip:'LM Studio 里打开 Local Server，端口默认 1234'},
  {id:'koboldcpp', name:'KoboldCpp（本地）', base:'http://127.0.0.1:5001/v1', key:'本地程序无需密钥',
   models:[], tip:'KoboldCpp 启动后默认监听 5001 端口'},
  {id:'llamacpp', name:'llama.cpp（本地）', base:'http://127.0.0.1:8080/v1', key:'本地程序无需密钥',
   models:[], tip:'llama-server 默认监听 8080 端口'},
  {id:'vllm', name:'vLLM（本地）', base:'http://127.0.0.1:8000/v1', key:'本地程序无需密钥',
   models:[], tip:'vLLM 服务默认监听 8000 端口'},
];

function providerById(id) { return PROVIDERS.find(p => p.id === id) || PROVIDERS[0]; }
function renderProviderOptions() {
  $('cfgProviderType').innerHTML = PROVIDERS.map(p =>
    '<option value="' + p.id + '">' + p.name + '</option>').join('');
}
/* 模型下拉：列表来自预设或检测结果，末项固定「手动输入…」 */
const MODEL_CUSTOM = '__custom__';
function modelValue() {
  return $('cfgModel').hidden ? $('cfgModelSel').value : ($('cfgModel').value || '').trim();
}
function syncModelInput() {
  const isCustom = $('cfgModelSel').value === MODEL_CUSTOM;
  $('cfgModel').hidden = !isCustom;
  if (isCustom) setTimeout(() => $('cfgModel').focus(), 0);
}
function fillModelSelect(models, current) {
  const sel = $('cfgModelSel');
  const arr = models || [];
  const cur = (current === undefined ? modelValue() : (current || '')).trim();
  sel.innerHTML = '';
  const add = (v, label) => {
    const o = document.createElement('option');
    o.value = v; o.textContent = label || v; sel.appendChild(o);
  };
  arr.forEach(m => add(m));
  if (!arr.length) add('', '（尚未检测，点右侧按钮拉取）');
  if (cur && !arr.includes(cur)) add(cur, cur + '（当前）');
  add(MODEL_CUSTOM, '手动输入…');
  /* 优先保留当前模型（包括手填、不在预设列表里的），避免打开连接时被悄悄换成第一个 */
  if (cur) sel.value = cur;
  else if (arr.length) sel.value = arr[0];
  else sel.value = '';
  syncModelInput();
}
function readFields() {
  return {base_url: $('cfgBase').value.trim(), api_key: $('cfgKey').value.trim(), model: modelValue()};
}
/* 切换接口类型：每个类型各存一份地址/密钥/模型，切回来自动恢复 */
function applyProvider(id, seed) {
  const p = providerById(id);
  curProvider = p.id;
  $('cfgProviderType').value = p.id;
  if (seed && !profiles[p.id]) profiles[p.id] = seed;
  const saved = profiles[p.id] || {};
  const models = p.models || [];
  $('cfgBase').value = saved.base_url !== undefined ? saved.base_url : p.base;
  $('cfgBase').placeholder = p.base || 'https://你的网关地址/v1';
  $('cfgKey').value = saved.api_key || '';
  $('cfgKey').placeholder = p.key;
  $('provTip').textContent = p.tip;
  fillModelSelect(models, saved.model || models[0] || '');
  $('cfgModel').placeholder = models.length ? ('常用：' + models[0]) : '手动输入模型名';
}
async function detectModels(silent) {
  const btn = $('btnModels'); btn.disabled = true;
  if (!silent) $('modelHint').textContent = '检测中…';
  try {
    const r = await post('/api/models', {base_url:$('cfgBase').value.trim(), api_key:$('cfgKey').value.trim()});
    if (r.ok) {
      const keep = modelValue();
      fillModelSelect(r.models, keep);
      $('modelHint').textContent = '检测到 ' + r.models.length + ' 个模型，可在下拉里选';
      if (r.models.length && (!keep || (!silent && !r.models.includes(keep)))) {
        $('cfgModelSel').value = r.models[0];
        syncModelInput();
        if (!silent) toast('已自动选择：' + r.models[0]);
      }
    } else {
      $('modelHint').textContent = '检测失败：' + (r.message || '').slice(0, 90);
      if (!silent) toast('检测失败，可手动输入模型名');
    }
  } catch (e) {
    $('modelHint').textContent = '检测失败：' + e.message;
  }
  btn.disabled = false;
}

let connGroups = [], connGroup = 'all';
function connName(g) {
  const p = PROVIDERS.find(x => x.id === g.id);
  if (p) return p.name.replace(/（[^）]*）|\([^)]*\)/g, '').trim();
  try { return new URL(g.base_url).hostname; } catch (e) { return g.id; }
}
async function loadConnections() {
  const box = $('connList');
  box.innerHTML = '<div class="conn-empty">检测已配置的接口…</div>';
  try {
    const r = await post('/api/models/all', {});
    connGroups = r.groups || [];
    modelCurProvider = r.current || '';
    if (connGroup !== 'all' && !connGroups.some(g => g.id === connGroup)) connGroup = 'all';
    renderConnections();
  } catch (e) {
    box.innerHTML = '<div class="conn-empty">读取连接失败</div>';
  }
}
function renderConnections() {
  const tabs = $('connTabs'), box = $('connList');
  tabs.innerHTML = '';
  const total = connGroups.reduce((n, g) => n + (g.models || []).length, 0);
  const addTab = (id, label, count) => {
    const b = document.createElement('button');
    b.className = 'conn-tab' + (connGroup === id ? ' active' : '');
    b.innerHTML = '<span></span><i></i>';
    b.querySelector('span').textContent = label;
    b.querySelector('i').textContent = count;
    b.onclick = () => { connGroup = id; renderConnections(); };
    tabs.appendChild(b);
  };
  addTab('all', '全部', total);
  connGroups.forEach(g => addTab(g.id, connName(g), (g.models || []).length));

  box.innerHTML = '';
  const shown = connGroup === 'all' ? connGroups : connGroups.filter(g => g.id === connGroup);
  if (!shown.length) {
    box.innerHTML = '<div class="conn-empty">' + (connGroups.length
      ? '该接口下没有连接' : '还没有已配置的接口，点右上角「新增接口」') + '</div>';
    return;
  }
  shown.forEach(g => {
    const row = document.createElement('div');
    row.className = 'conn-row';
    row.innerHTML = '<div class="conn-main"><span class="conn-name"></span>'
      + '<span class="conn-host"></span><span class="conn-quota" hidden></span></div>'
      + '<span class="conn-badge ' + (g.ok ? 'on' : 'off') + '"></span>'
      + '<span class="conn-ms" title="检测耗时"></span>'
      + '<span class="conn-models"></span>'
      + '<div class="conn-ops"><button class="mini-btn" data-op="test">测试</button>'
      + '<button class="mini-btn" data-op="edit">编辑</button>'
      + '<button class="mini-btn danger" data-op="del">删除</button></div>';
    row.querySelector('.conn-name').textContent = connName(g);
    row.querySelector('.conn-host').textContent = g.base_url;
    loadConnQuota(g.id === 'current' ? (modelCurProvider || '') : g.id, row.querySelector('.conn-quota'));
    const badge = row.querySelector('.conn-badge');
    badge.textContent = g.ok ? '已连接' : '连接失败';
    badge.title = g.message || '';
    row.querySelector('.conn-ms').textContent = g.ms ? g.ms + 'ms' : '';
    row.querySelector('.conn-models').textContent = (g.models || []).length + ' 个模型';
    row.querySelector('[data-op="test"]').onclick = async () => {
      const p = profiles[g.id] || {};
      const key = p.api_key || (g.id === 'current' ? (curConfig.api_key || '') : '');
      const r = await post('/api/test', {base_url: g.base_url, api_key: key, model: p.model || ''});
      toast(r.ok ? (connName(g) + ' 连接正常') : (r.message || '连接失败').slice(0, 90));
    };
    row.querySelector('[data-op="edit"]').onclick = () => editConnection(g);
    row.querySelector('[data-op="del"]').onclick = async () => {
      const pid = g.id === 'current' ? (modelCurProvider || '') : g.id;
      if (!pid) return toast('该连接的配置尚未保存，无法删除');
      if (!await uiConfirm('删除连接', '确定删除「' + escapeHtml(connName(g)) + '」这个接口配置？<br><span class="hint">只删除本机保存的连接记录，不影响接口服务商。不可恢复。</span>',
          {danger:true, okText:'确认删除'})) return;
      try {
        const r = await post('/api/config/delete_profile', {id: pid});
        if (!r.ok) throw new Error(r.message || '删除失败');
        toast('已删除 ' + connName(g));
        await loadConfig();
        loadConnections();
      } catch (e) { toast(e.message || '删除失败'); }
    };
    box.appendChild(row);
  });
}
/* 连接列表每行的已用 / 剩余额度 */
async function loadConnQuota(pid, el) {
  try {
    /* 旧配置可能没有 profiles 记录（pid 为空），此时直接按当前配置查 */
    const r = await api('/api/quota' + (pid ? '?pid=' + encodeURIComponent(pid) : ''));
    if (!r || !r.success) return;
    const type = r.display_type || 'USD';
    const sym = type === 'TOKENS' ? '' : (r.symbol != null ? r.symbol : '$');
    const unit = type === 'TOKENS' ? ' 代币' : '';
    const part = [];
    if (r.used != null) part.push('已用 ' + sym + fmtQuota(r.used, type) + unit);
    if (r.remaining != null) part.push('剩余 ' + sym + fmtQuota(r.remaining, type) + unit);
    if (!part.length) return;
    el.textContent = part.join(' · ');
    el.title = r.total != null ? '总额度 ' + sym + fmtQuota(r.total, type) + unit : (r.note || '');
    el.hidden = false;
  } catch (e) {}
}
/* 增改接口：用程序内的确认弹窗（标题 + 表单 + 取消/确定） */
let connProfilesBackup = null, connProviderBackup = '';
function openConnEditor(g) {
  connProfilesBackup = JSON.parse(JSON.stringify(profiles || {}));
  connProviderBackup = curProvider;
  renderProviderOptions();
  if (g) {
    const pid = g.id === 'current' ? (modelCurProvider || 'generic') : g.id;
    applyProvider(pid, null);
    const p = profiles[pid] || {};
    const keyFallback = (g.id === 'current' || pid === (curConfig.provider || ''))
      ? (curConfig.api_key || '') : '';
    $('cfgBase').value = g.base_url;
    $('cfgKey').value = p.api_key || keyFallback;
    fillModelSelect(g.models || [], p.model || (pid === modelCurProvider ? currentModel : ''));
    $('connEditTitle').textContent = '编辑连接';
    $('connEditName').textContent = connName(g);
  } else {
    const used = new Set(Object.keys(profiles || {}).filter(id => (profiles[id] || {}).base_url));
    const next = PROVIDERS.find(p => !used.has(p.id)) || PROVIDERS[0];
    applyProvider(next.id, null);
    $('cfgBase').value = ''; $('cfgKey').value = '';
    fillModelSelect([], '');
    $('connEditTitle').textContent = '新增接口';
    $('connEditName').textContent = '';
  }
  $('modelHint').textContent = '';
  $('connMask').hidden = false;
  setTimeout(() => $('cfgBase').focus(), 30);
}
function closeConnEditor(keep) {
  if (!keep) {
    if (connProfilesBackup) profiles = connProfilesBackup;   // 取消时丢弃弹窗里切换接口留下的草稿
    if (connProviderBackup) curProvider = connProviderBackup;
  }
  connProfilesBackup = null;
  connProviderBackup = '';
  $('connMask').hidden = true;
}
function editConnection(g) { openConnEditor(g); }
$('btnConnAdd').onclick = () => openConnEditor(null);
$('btnConnCancel').onclick = () => closeConnEditor();
$('btnConnSave').onclick = async () => {
  const btn = $('btnConnSave'); btn.disabled = true;
  try {
    const base = $('cfgBase').value.trim(), key = $('cfgKey').value.trim(), model = modelValue();
    const pid = $('cfgProviderType').value;
    if (!/^https?:\/\//i.test(base)) return toast('请填写完整的接口地址（以 http:// 或 https:// 开头）');
    if (!model) return toast('请先检测并选择模型，或手动输入模型名');
    const payload = collectConfig();
    payload.provider = pid; payload.base_url = base; payload.api_key = key; payload.model = model;
    payload.profiles = Object.assign({}, profiles, {[pid]: {base_url: base, api_key: key, model}});
    await post('/api/config', payload);
    profiles = payload.profiles;
    curProvider = pid;
    curConfig = Object.assign({}, curConfig, {provider: pid, base_url: base, api_key: key, model});
    currentModel = model || '';
    $('sidebarModel').textContent = currentModel || '未配置模型';
    $('composerModel').textContent = currentModel || '未配置模型';
    clearDirty();
    closeConnEditor(true);
    toast('接口已保存');
    if ($('view-settings').classList.contains('active')) loadConnections();
    refreshQuota();
    refreshPerf();
  } catch (e) {
    toast('保存失败：' + (e.message || ''));
  } finally {
    btn.disabled = false;
  }
};
$('btnConnTest').onclick = async () => {
  const r = await post('/api/test', {base_url:$('cfgBase').value.trim(), api_key:$('cfgKey').value.trim(), model:modelValue()});
  toast(r.ok ? '连接正常' : ('失败：' + (r.message || '').slice(0, 80)));
};
$('btnModels').onclick = () => detectModels(false);
$('cfgModelSel').onchange = () => syncModelInput();
$('cfgProviderType').onchange = () => {
  profiles[curProvider] = readFields();
  applyProvider($('cfgProviderType').value, null);
  $('modelHint').textContent = '';
  if ($('cfgBase').value.trim()) detectModels(true);
};
$('cfgBase').addEventListener('change', () => detectModels(true));

function applyServerConfig(c) {
  curConfig = c || {};
  profiles = c.profiles || {};
  curProvider = c.provider || '';
  currentModel = c.model || '';
  chatMode = c.chat_mode || 'ask';
  paintChatMode();
  $('sidebarModel').textContent = currentModel || '未配置模型';
  $('composerModel').textContent = currentModel || '未配置模型';
}
async function loadConfig() {
  window.__configLoaded = false;
  const c = await api('/api/config');
  applyServerConfig(c);
  $('cfgPrompt').value = c.system_prompt || '';
  $('cfgTemp').value = c.temperature ?? 0.7; $('cfgMax').value = c.max_tokens || 2048;
  $('cfgHistory').value = c.history_tokens == null ? 12000 : c.history_tokens;
  $('cfgProvider').value = c.search_provider || 'bing'; $('cfgSearchKey').value = c.search_api_key || '';
  $('cfgMarkets').value = c.market_urls || '';
  $('cfgChatMode').value = c.chat_mode || 'ask';
  /* 沙盒保留期：预设值直接选，其他天数走「自定义」 */
  const sbRetain = Number(c.sandbox_retain_days == null ? 7 : c.sandbox_retain_days);
  if ([7, 14, 30, 0].includes(sbRetain)) {
    $('cfgSbRetain').value = String(sbRetain);
    $('cfgSbRetainDays').hidden = true;
  } else {
    $('cfgSbRetain').value = 'custom';
    $('cfgSbRetainDays').hidden = false;
    $('cfgSbRetainDays').value = String(sbRetain);
  }
  $('cfgSbMaxMb').value = c.sandbox_max_mb == null ? 500 : c.sandbox_max_mb;
  $('cfgSbMaxFiles').value = c.sandbox_max_files == null ? 200 : c.sandbox_max_files;
  /* 背景外观从 settings.json 恢复 */
  bgState.mode = c.bg_mode || 'default';
  bgState.image = c.bg_image || '';
  clarityVal = clampPct(c.bg_clarity, 60);
  frostVal = clampPct(c.bg_frost, 30);
  $('bgClarity').value = String(clarityVal);
  $('bgFrost').value = String(frostVal);
  updateBgLook();
  paintBg();
  $('panelAlpha').value = String(c.panel_alpha ?? 60);
  applyPanelAlpha(c.panel_alpha ?? 60);
  perfPctMode = !!c.perf_pct_mode;
  updatePerfModeUI();
  applyUiScale(Math.round((Number(c.ui_scale) || 1) * 100));
  window.__configLoaded = true;
  clearDirty();
  refreshQuota();
  refreshPerf();
}
function collectConfig() {
  return {provider:curProvider, profiles:profiles,
    base_url:curConfig.base_url || '', api_key:curConfig.api_key || '', model:currentModel,
    system_prompt:$('cfgPrompt').value, temperature:parseFloat($('cfgTemp').value), max_tokens:parseInt($('cfgMax').value),
    history_tokens:(function (v) {
      v = String(v == null ? '' : v).trim();
      return v === '' ? 12000 : Math.max(0, parseInt(v) || 0);   // 空 = 默认 12000，显式 0 = 不限制
    })($('cfgHistory').value),
    search_provider:$('cfgProvider').value, search_api_key:$('cfgSearchKey').value.trim(),
    market_urls:$('cfgMarkets').value.split('\n').map(s=>s.trim()).filter(Boolean).join('\n'),
    bg_mode:bgState.mode, bg_image:bgState.image,
    bg_clarity:Math.round(clarityVal), bg_frost:Math.round(frostVal),
    panel_alpha:Math.round(panelAlphaNum), perf_pct_mode:perfPctMode,
    ui_scale:uiScale, chat_mode:$('cfgChatMode').value,
    sandbox_retain_days:readSbRetain(),
    sandbox_max_mb:(function (v) { v = parseInt(v); return Number.isFinite(v) && v > 0 ? v : 0; })($('cfgSbMaxMb').value),
    sandbox_max_files:(function (v) { v = parseInt(v); return Number.isFinite(v) && v > 0 ? v : 0; })($('cfgSbMaxFiles').value)};
}
/* 二级窗口保存后回到主窗口：同步接口/模型状态（不动设置页正在编辑的输入） */
window.addEventListener('focus', async () => {
  if (!window.__configLoaded) return;
  try {
    applyServerConfig(await api('/api/config'));
    if ($('view-settings').classList.contains('active')) loadConnections();
  } catch (e) {}
});
/* ---------- 设置脏检测：改了没保存时，切页签弹窗提醒 ---------- */
let settingsDirty = false;
function updateDirtyUI() {
  const btn = $('btnSave');
  if (btn) {
    btn.classList.toggle('dirty', settingsDirty);
    btn.textContent = settingsDirty ? '保存设置 ●' : '保存设置';
  }
  const note = $('saveNote');
  if (note) {
    note.classList.toggle('dirty', settingsDirty);
    if (settingsDirty) note.textContent = '有未保存的更改';
    else if (note.textContent === '有未保存的更改') note.textContent = '';
  }
}
function markDirty() {
  if (!window.__configLoaded || settingsDirty) return;
  settingsDirty = true;
  updateDirtyUI();
}
function clearDirty() {
  settingsDirty = false;
  updateDirtyUI();
}
const settingsRoot = $('view-settings');
settingsRoot.addEventListener('input', e => { if (e.target.matches('input, textarea')) markDirty(); });
settingsRoot.addEventListener('change', e => { if (e.target.matches('input, select, textarea')) markDirty(); });

async function saveConfig() {
  const payload = collectConfig();
  await post('/api/config', payload);
  applyServerConfig(payload);   // 同步 curConfig：之后只保存显示偏好等局部写回时不会带回旧值
  refreshQuota();
  clearDirty();
  if ($('view-settings').classList.contains('active')) loadConnections();
}
function flashSavedNote() {
  $('saveNote').textContent = '已保存';
  setTimeout(() => $('saveNote').textContent = '', 2500);
}
$('btnSave').onclick = async () => {
  await saveConfig();
  flashSavedNote();
  toast('设置已保存');
};
function noteSaved(text) {
  $('saveNote').textContent = text;
  setTimeout(() => $('saveNote').textContent = '', 2500);
}
$('btnWipeSessions').onclick = async () => {
  if (!await uiConfirm('清空全部会话',
      '将删除<b>全部对话</b>，保留所有接口配置与密钥。<br><span class="hint">不可恢复，建议先确认没有还需要保留的对话。</span>',
      {danger:true, okText:'确认清空会话'})) return;
  const r = await post('/api/sessions/clear_all');
  current = await post('/api/sessions/new');
  sessions = [current];
  loadSessions();
  noteSaved('已清空会话');
  toast('已清空 ' + (r.sessions || 0) + ' 个对话');
};
$('btnWipeKeys').onclick = async () => {
  if (!await uiConfirm('清空全部密钥',
      '将清空<b>各接口保存的 API 密钥</b>，接口地址和模型保持不变。<br><span class="hint">不可恢复，清空后需重新填写密钥才能调用接口。</span>',
      {danger:true, okText:'确认清空密钥'})) return;
  await post('/api/config/clear_keys');
  await loadConfig();
  noteSaved('已清空密钥');
  toast('已清空全部密钥');
};

/* ---------- 文件沙盒：AI 生成的文件先落在 data/sandbox，确认后再另存 ---------- */
let sandboxFiles = [], sandboxStats = {}, sandboxLoaded = false;

function readSbRetain() {
  const v = $('cfgSbRetain').value;
  if (v === 'custom') {
    const n = parseInt($('cfgSbRetainDays').value, 10);
    return Number.isFinite(n) && n > 0 ? Math.min(3650, n) : 7;
  }
  return Math.max(0, parseInt(v, 10) || 0);
}
$('cfgSbRetain').onchange = () => {
  const custom = $('cfgSbRetain').value === 'custom';
  $('cfgSbRetainDays').hidden = !custom;
  if (custom) setTimeout(() => $('cfgSbRetainDays').focus(), 0);
};

function fmtBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + ' B';
  if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
  return (n / 1048576).toFixed(1) + ' MB';
}
function sbDate(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000), p = n => String(n).padStart(2, '0');
  return (d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}
function sbExtBadge(f) {
  const ext = String((f && f.ext) || '').toLowerCase();
  const map = {docx:'W', doc:'W', pptx:'PPT', ppt:'PPT', xlsx:'XLS', xls:'XLS'};
  return map[ext] || (ext ? ext.toUpperCase().slice(0, 4) : 'FILE');
}
async function saveSandboxFile(data) {
  if (!data || !data.id) return toast('文件信息不完整');
  if (window.pywebview && window.pywebview.api && window.pywebview.api.save_sandbox_file) {
    try {
      const dest = await window.pywebview.api.save_sandbox_file(data.id);
      if (dest) toast('已保存到：' + dest);
      else toast('已取消，或文件已被清理');
    } catch (e) { toast('保存失败：' + (e.message || e)); }
    return;
  }
  const a = document.createElement('a');
  a.href = '/api/sandbox/dl?id=' + encodeURIComponent(data.id) + '&inline=0';
  a.download = data.name || '沙盒文件';
  a.click();
}
async function loadSandbox() {
  try {
    const r = await api('/api/sandbox');
    sandboxFiles = r.files || [];
    sandboxStats = r.stats || {};
    sandboxLoaded = true;
    renderSandbox();
    renderChatFiles();
  } catch (e) {
    toast('读取沙盒失败：' + (e.message || e));
  }
}
function renderSandbox() {
  const stats = sandboxStats || {}, files = sandboxFiles || [];
  if ($('sbCount')) $('sbCount').textContent = files.length;
  const chips = [
    ['文件数', files.length + (stats.max_files > 0 ? ' / ' + stats.max_files : '')],
    ['已用空间', fmtBytes(stats.bytes) + (stats.max_mb > 0 ? ' / ' + stats.max_mb + ' MB' : '')],
    ['保留期', stats.retain_days > 0 ? stats.retain_days + ' 天' : '永不删除'],
    ['永久保留', (stats.keep_count || 0) + ' 个'],
  ];
  const sbox = $('sbStats');
  sbox.innerHTML = '';
  chips.forEach(([k, v]) => {
    const el = document.createElement('span');
    el.className = 'sb-stat';
    el.innerHTML = '<b></b><i></i>';
    el.querySelector('b').textContent = v;
    el.querySelector('i').textContent = k;
    sbox.appendChild(el);
  });
  $('sbDir').textContent = stats.dir ? '沙盒目录：' + stats.dir : '';
  const list = $('sbList');
  list.innerHTML = '';
  $('sbEmpty').hidden = !!files.length;
  files.forEach(f => list.appendChild(makeSandboxRow(f)));
}
function makeSandboxRow(f) {
  const row = document.createElement('div');
  row.className = 'sb-row';
  row.innerHTML = '<span class="sb-ext"></span>'
    + '<div class="sb-main"><div class="sb-name-row"><span class="sb-name"></span><span class="sb-retain"></span></div>'
    + '<div class="sb-tags"></div><div class="sb-meta"></div></div>'
    + '<div class="sb-ops"><button class="mini-btn" data-op="save">另存为</button>'
    + '<button class="mini-btn" data-op="keep"></button>'
    + '<button class="mini-btn" data-op="tag">标签</button>'
    + '<button class="mini-btn danger" data-op="del">删除</button></div>';
  const badge = row.querySelector('.sb-ext');
  badge.textContent = sbExtBadge(f);
  badge.title = f.type_label || '';
  row.querySelector('.sb-name').textContent = f.name || '未命名文件';
  const retain = row.querySelector('.sb-retain');
  retain.textContent = f.keep_forever ? '永久保留' : (f.retain_text || '');
  retain.classList.toggle('permanent', !!f.keep_forever);
  const tags = row.querySelector('.sb-tags');
  const addTag = (label, removable) => {
    if (!label) return;
    const t = document.createElement('span');
    t.className = 'sb-tag';
    t.textContent = label;
    if (removable) {
      const x = document.createElement('b');
      x.textContent = '×';
      x.title = '移除标签';
      x.onclick = async () => {
        await post('/api/sandbox/tags', {id: f.id, tags: (f.tags || []).filter(v => v !== label)});
        loadSandbox();
      };
      t.appendChild(x);
    }
    tags.appendChild(t);
  };
  addTag(f.type_label, false);
  if (f.session_title) addTag('来自：' + f.session_title, false);
  (f.tags || []).forEach(t => addTag(t, true));
  const add = document.createElement('span');
  add.className = 'sb-tag add';
  add.textContent = '+ 标签';
  add.onclick = async () => {
    const val = await uiPrompt('添加标签', {label: '给「' + (f.name || '文件') + '」加一个标签（最多 12 个字）', placeholder: '例如：周报'});
    if (!val) return;
    const tag = String(val).trim().slice(0, 12);
    if (!tag || (f.tags || []).includes(tag)) return;
    await post('/api/sandbox/tags', {id: f.id, tags: [...(f.tags || []), tag]});
    loadSandbox();
  };
  tags.appendChild(add);
  const meta = [fmtBytes(f.size)];
  if (f.created_at) meta.push(sbDate(f.created_at));
  if (!f.keep_forever && f.days_left != null) {
    meta.push(f.days_left > 0 ? ('剩 ' + f.days_left + ' 天') : '已到期，待清理');
  }
  row.querySelector('.sb-meta').textContent = meta.join(' · ');
  const keepBtn = row.querySelector('[data-op="keep"]');
  keepBtn.textContent = f.keep_forever ? '取消永久' : '永久保留';
  keepBtn.onclick = async () => {
    await post('/api/sandbox/keep', {id: f.id, keep: !f.keep_forever});
    loadSandbox();
  };
  row.querySelector('[data-op="save"]').onclick = () => saveSandboxFile(f);
  row.querySelector('[data-op="tag"]').onclick = add.onclick;
  row.querySelector('[data-op="del"]').onclick = async () => {
    if (!await uiConfirm('删除沙盒文件',
        '确定删除「' + escapeHtml(f.name || '') + '」？<br><span class="hint">只删除沙盒里的副本，另存到电脑上的文件不受影响。</span>',
        {danger:true, okText:'删除'})) return;
    await post('/api/sandbox/delete', {id: f.id});
    toast('已删除');
    loadSandbox();
  };
  return row;
}
/* 聊天里的沙盒文件卡片：像已发送的文件一样展示（图标 + 文件名 + 创建时间），点开直达 */
function sbFileIcon(f) {
  const ext = String((f && f.ext) || '').toLowerCase();
  const map = {
    xlsx: ['XLS', '#21a366'], xls: ['XLS', '#21a366'], csv: ['CSV', '#21a366'],
    docx: ['DOC', '#2b7cd3'], doc: ['DOC', '#2b7cd3'],
    pptx: ['PPT', '#d24726'], ppt: ['PPT', '#d24726'],
    pdf: ['PDF', '#d93025'],
    png: ['IMG', '#7b61ff'], jpg: ['IMG', '#7b61ff'], jpeg: ['IMG', '#7b61ff'],
    gif: ['IMG', '#7b61ff'], webp: ['IMG', '#7b61ff'], bmp: ['IMG', '#7b61ff'],
    zip: ['ZIP', '#b8860b'], rar: ['ZIP', '#b8860b'], '7z': ['ZIP', '#b8860b'],
    md: ['MD', '#6b7280'], txt: ['TXT', '#6b7280'],
  };
  return map[ext] || [(ext ? ext.toUpperCase().slice(0, 3) : 'FILE'), '#6b7280'];
}
/* 创建时间：今天的只显示时分，更早的带月日 */
function sbClock(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000), p = n => String(n).padStart(2, '0');
  const now = new Date();
  const hm = p(d.getHours()) + ':' + p(d.getMinutes());
  const sameDay = d.getFullYear() === now.getFullYear()
    && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  return sameDay ? hm : ((d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + hm);
}
async function openPreview(data) {
  if (!data || !data.id) return;
  if (window.pywebview && window.pywebview.api && window.pywebview.api.open_preview) {
    try {
      const err = await window.pywebview.api.open_preview(data.id);
      if (err) toast('打不开预览：' + err);
    } catch (e) { toast('打不开预览：' + (e.message || e)); }
    return;
  }
  window.open('/preview.html?id=' + encodeURIComponent(data.id), '_blank');
}
function addSandboxCard(box, data, auto) {
  const d = document.createElement('div');
  d.className = 'sb-file';
  d.title = '点击在右侧窗口预览';
  d.tabIndex = 0;
  d.setAttribute('role', 'button');
  const icInfo = sbFileIcon(data);
  d.innerHTML = '<span class="sb-file-ic"></span>'
    + '<span class="sb-file-main"><span class="sb-file-name"></span><span class="sb-file-sub"></span></span>'
    + '<button class="sb-file-save" type="button" title="另存为…">'
    + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v10m0 0 4-4m-4 4-4-4"/><path d="M5 19h14"/></svg>'
    + '</button>';
  const ic = d.querySelector('.sb-file-ic');
  ic.textContent = icInfo[0];
  ic.style.color = icInfo[1];
  ic.style.background = icInfo[1] + '1f';
  d.querySelector('.sb-file-name').textContent = data.name || '未命名文件';
  d.querySelector('.sb-file-sub').textContent = '创建时间：' + (sbClock(data.created_at) || '刚刚');
  d.querySelector('.sb-file-save').onclick = e => { e.stopPropagation(); saveSandboxFile(data); };
  d.onclick = () => openPreview(data);
  d.onkeydown = e => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openPreview(data); }
  };
  /* 放在正文上方，和「先给文件、再说结论」的阅读顺序一致 */
  const body = box.querySelector ? box.querySelector('.msg-body') : null;
  if (body) body.before(d); else box.appendChild(d);
  /* 新生成的文件自动在屏幕右侧弹出预览窗口 */
  if (auto) openPreview(data);
  /* 流式期间会话记录还没刷新，先把这张卡片收进「本对话文件」栏 */
  if (data && data.id && !chatFileExtra.some(f => f.id === data.id)) chatFileExtra.push(data);
  renderChatFiles();
  const scroller = $('chatScroll');
  if (scroller) scroller.scrollTop = scroller.scrollHeight;
  loadSandbox().catch(() => {});   // 同步页签上的沙盒文件数
}

/* ---------- 本对话文件：聊天里出现过的沙盒文件收进顶栏，随时另存 ---------- */
let chatFileExtra = [];   // 流式期间刚生成、还没写进会话记录的卡片，先暂存在这里

function chatFileList() {
  const seen = {}, out = [];
  const add = (f) => {
    if (!f || f.kind !== 'sandbox' || !f.id || seen[f.id]) return;
    seen[f.id] = 1;
    out.push(f);
  };
  ((current && current.messages) || []).forEach(m => (m.files || []).forEach(add));
  chatFileExtra.forEach(add);
  return out;
}
function renderChatFiles() {
  const bar = $('chatFiles');
  if (!bar) return;
  const list = chatFileList();
  const badge = $('cfCount');
  if (badge) badge.textContent = list.length;
  bar.hidden = !list.length;
  const strip = $('cfList');
  if (!strip) return;
  strip.innerHTML = '';
  list.forEach(f => {
    const item = document.createElement('span');
    item.className = 'cf-item';
    item.innerHTML = '<span class="cf-ext"></span><span class="cf-name"></span>'
      + '<button class="cf-save" type="button">另存为</button>';
    item.querySelector('.cf-ext').textContent = sbExtBadge(f);
    const name = item.querySelector('.cf-name');
    name.textContent = f.name || '未命名文件';
    name.title = [f.type_label, f.keep_forever ? '永久保留' : f.retain_text].filter(Boolean).join(' · ') || name.textContent;
    const save = item.querySelector('.cf-save');
    /* 已经不在沙盒里的（到期清理或手动删除）只留灰条目，避免点了报错 */
    if (!sandboxLoaded || (sandboxFiles || []).some(s => s.id === f.id)) {
      save.onclick = () => saveSandboxFile(f);
    } else {
      item.classList.add('gone');
      name.title += '（已从沙盒清理）';
      save.remove();
    }
    strip.appendChild(item);
  });
}
const CF_COLLAPSED_KEY = 'chat_files_collapsed';
function paintCfCollapsed() {
  let on = false;
  try { on = localStorage.getItem(CF_COLLAPSED_KEY) === '1'; } catch (e) {}
  const bar = $('chatFiles');
  if (bar) bar.classList.toggle('collapsed', on);
}
if ($('btnCfToggle')) $('btnCfToggle').onclick = () => {
  const bar = $('chatFiles');
  if (!bar) return;
  const on = !bar.classList.contains('collapsed');
  bar.classList.toggle('collapsed', on);
  try { localStorage.setItem(CF_COLLAPSED_KEY, on ? '1' : '0'); } catch (e) {}
};
if ($('btnCfSandbox')) $('btnCfSandbox').onclick = () => {
  const tab = document.querySelector('.tab[data-view="sandbox"]');
  if (tab) tab.click();
};
paintCfCollapsed();

$('btnSbRefresh').onclick = () => loadSandbox();
$('btnSbCleanup').onclick = async () => {
  const r = await post('/api/sandbox/cleanup', {});
  sandboxFiles = r.files || [];
  sandboxStats = r.stats || {};
  renderSandbox();
  toast(r.removed && r.removed.length ? ('已清理 ' + r.removed.length + ' 个文件') : '没有需要清理的文件');
};

/* ---------- 背景外观（持久化到 settings.json，重启不丢） ---------- */
const bgState = {mode:'default', image:'', clarity:60, frost:30, alpha:60};

function paintBg(mode, image) {
  if (image !== undefined) bgState.image = image;
  if (mode) bgState.mode = mode;
  const img = bgState.image;
  let m = bgState.mode || 'default';
  if (m === 'custom' && !img) m = 'default';
  document.body.dataset.bg = m;
  $('bgLayer').style.backgroundImage = img ? 'url("' + img + '")' : '';
  document.querySelectorAll('.bg-opt').forEach(el => {
    const on = el.dataset.bg === m;
    el.classList.toggle('active', on);
    el.setAttribute('aria-pressed', String(on));
  });
  $('bgCustomSwatch').style.backgroundImage = img ? 'url("' + img + '")' : '';
  $('btnBgClear').disabled = !img;
  markDirty();
}
paintBg();

function clampPct(v, def) {
  const n = Number(v);
  return Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : def;
}
let clarityVal = clampPct(bgState.clarity, 60);
let frostVal = clampPct(bgState.frost, 30);
function updateBgLook() {
  const t = clarityVal / 100, f = frostVal / 100;
  const root = document.documentElement.style;
  root.setProperty('--bg-dim', (0.95 - 0.95 * t).toFixed(3));
  root.setProperty('--bg-blur', ((1 - t) * 12 + f * 10).toFixed(1) + 'px');
  root.setProperty('--bg-saturate', (1.02 - 0.35 * f).toFixed(3));
  root.setProperty('--frost-veil', (f * 0.28).toFixed(3));
  root.setProperty('--grain-opacity', (0.045 + f * 0.055).toFixed(3));
  $('bgClarityVal').textContent = Math.round(clarityVal) + '%';
  $('bgFrostVal').textContent = Math.round(frostVal) + '%';
  bgState.clarity = clarityVal;
  bgState.frost = frostVal;
  markDirty();
}
function setClarity(v) { clarityVal = clampPct(v, 60); updateBgLook(); }
function setFrost(v) { frostVal = clampPct(v, 30); updateBgLook(); }
$('bgClarity').value = String(clarityVal);
$('bgFrost').value = String(frostVal);
updateBgLook();
$('bgClarity').addEventListener('input', e => setClarity(e.target.value));
$('bgFrost').addEventListener('input', e => setFrost(e.target.value));

let panelAlphaNum = clampPct(bgState.alpha, 60);
function applyPanelAlpha(v) {
  panelAlphaNum = clampPct(v, 60);
  const t = panelAlphaNum / 100;
  document.documentElement.style.setProperty('--panel-alpha', (1 - 0.62 * t).toFixed(3));
  document.documentElement.style.setProperty('--panel-blur', (6 + 12 * t).toFixed(1) + 'px');
  $('panelAlphaVal').textContent = Math.round(panelAlphaNum) + '%';
  bgState.alpha = panelAlphaNum;
  markDirty();
}
$('panelAlpha').value = String(panelAlphaNum);
applyPanelAlpha(panelAlphaNum);
$('panelAlpha').addEventListener('input', e => applyPanelAlpha(e.target.value));

let uiScale = 1;
function applyUiScale(v) {
  const n = Number(v);
  uiScale = Number.isFinite(n) ? Math.max(90, Math.min(150, n)) / 100 : 1;
  document.documentElement.style.setProperty('--font-scale', String(uiScale));
  $('uiScale').value = String(Math.round(uiScale * 100));
  $('uiScaleVal').textContent = Math.round(uiScale * 100) + '%';
  markDirty();
}
$('uiScale').addEventListener('input', e => applyUiScale(e.target.value));

$('bgGrid').addEventListener('click', e => {
  const btn = e.target.closest('.bg-opt');
  if (!btn) return;
  if (btn.dataset.bg === 'custom' && !bgState.image) {
    $('bgFile').click();
    return;
  }
  paintBg(btn.dataset.bg);
});
$('btnBgUpload').onclick = () => $('bgFile').click();
$('bgFile').onchange = async e => {
  const f = e.target.files[0];
  e.target.value = '';
  if (!f) return;
  if (!f.type.startsWith('image/')) return toast('请选择图片文件');
  if (f.size > 12 * 1024 * 1024) return toast('图片超过 12MB，请换一张');
  const data = await shrinkImage(f, 1600);
  if (!data) return toast('图片读取失败');
  paintBg('custom', data);
  toast('背景已更新，点「保存设置」后重启仍保留');
};
$('btnBgClear').onclick = () => {
  paintBg('default', '');
  toast('已恢复默认背景，点「保存设置」后生效');
};

document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    if (cancelEdit()) return;
    if (!$('modelPop').hidden) return closeModelPop();
    if (!$('modePop').hidden) return closeModePop();
    if (!$('skillEditorMask').hidden) return closeSkillEditor();
    setSidebar(false);
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    $('btnNew').click();
  }
});

/* 自绘标题栏：最小化 / 最大化(双击品牌区) / 关闭；顶栏拖动与 8 向缩放交给系统原生 */
function initWindowControls() {
  const min = $('btnWinMin'), max = $('btnWinMax'), cls = $('btnWinClose');
  const wa = () => (window.pywebview && window.pywebview.api) || {};
  const SVG_MAX = '<rect x="3.5" y="3.5" width="9" height="9" rx="1"/>';
  const SVG_REST = '<path d="M5.5 3.5h7v7h-7z M3.5 5.5h9v9H3.5z" fill="none"/>';
  let _winMax = false;
  const setIcon = (v) => {
    if (max && max.querySelector('svg')) max.querySelector('svg').innerHTML = v ? SVG_REST : SVG_MAX;
  };
  const toggle = async () => {
    try { _winMax = !!(await wa().win_toggle_max()); } catch (e) { _winMax = !_winMax; }
    setIcon(_winMax);
  };
  if (min) min.onclick = () => { try { wa().win_min(); } catch (e) {} };
  if (max) max.onclick = toggle;
  if (cls) cls.onclick = () => { try { wa().win_close(); } catch (e) {} };
  const brand = document.querySelector('.brand');
  if (brand) brand.ondblclick = toggle;
  const topBar = document.querySelector('.topbar');
  if (topBar) topBar.addEventListener('mousedown', (e) => {
    if (e.button !== 0) return;
    if (e.target.closest('button, input, a, select, textarea')) return;
    e.preventDefault();
    try { wa().start_drag(); } catch (err) {}
  });
  document.querySelectorAll('[data-resize]').forEach((el) => {
    el.addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      const ht = parseInt(el.getAttribute('data-resize'), 10);
      try { wa().start_resize(ht); } catch (err) {}
    });
  });
  setInterval(async () => {
    try {
      const m = !!(await wa().win_is_max());
      if (m !== _winMax) { _winMax = m; setIcon(m); }
    } catch (e) {}
  }, 600);
}
initWindowControls();

bindSuggests(document);
restoreSpeed();
loadConfig().catch(() => {});
loadSessions().catch(() => {});
loadSandbox().catch(() => {});
