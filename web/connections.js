'use strict';
const $ = (id) => document.getElementById(id);

const PROVIDERS = [
  {id:'generic', name:'通用（兼容 OpenAI）', base:'', key:'sk-...', models:[], tip:'任何兼容 OpenAI 的网关'},
  {id:'deepseek', name:'DeepSeek', base:'https://api.deepseek.com/v1', key:'sk-...', models:['deepseek-chat','deepseek-reasoner'], tip:'platform.deepseek.com 申请密钥'},
  {id:'openai', name:'OpenAI', base:'https://api.openai.com/v1', key:'sk-...', models:['gpt-4o','gpt-4o-mini','gpt-4.1'], tip:'需海外网络'},
  {id:'openrouter', name:'OpenRouter', base:'https://openrouter.ai/api/v1', key:'sk-or-...', models:[], tip:'openrouter.ai/keys 申请'},
  {id:'moonshot', name:'月之暗面 Kimi', base:'https://api.moonshot.cn/v1', key:'sk-...', models:['kimi-k2-0711-preview','moonshot-v1-32k'], tip:'platform.moonshot.cn 申请'},
  {id:'zhipu', name:'智谱 GLM', base:'https://open.bigmodel.cn/api/paas/v4', key:'...', models:['glm-4-plus','glm-4-flash'], tip:'open.bigmodel.cn 申请'},
  {id:'dashscope', name:'阿里云百炼', base:'https://dashscope.aliyuncs.com/compatible-mode/v1', key:'sk-...', models:['qwen-max','qwen-plus'], tip:'阿里云百炼控制台开通'},
  {id:'siliconflow', name:'硅基流动', base:'https://api.siliconflow.cn/v1', key:'sk-...', models:[], tip:'siliconflow.cn 注册'},
  {id:'volces', name:'火山方舟（豆包）', base:'https://ark.cn-beijing.volces.com/api/v3', key:'...', models:[], tip:'模型名填接入点 ID'},
  {id:'hunyuan', name:'腾讯混元', base:'https://api.hunyuan.cloud.tencent.com/v1', key:'sk-...', models:['hunyuan-turbos-latest','hunyuan-lite'], tip:'腾讯云控制台申请'},
  {id:'ollama', name:'Ollama（本地）', base:'http://127.0.0.1:11434/v1', key:'本地无需密钥', models:[], tip:'先启动 ollama serve'},
  {id:'basalt', name:'Basalt（本地）', base:'http://127.0.0.1:8080/v1', key:'本地无需密钥', models:[], tip:'先运行 basalt serve，默认端口 8080；支持一键卸载模型'},
  {id:'strata', name:'Strata（本地）', base:'http://127.0.0.1:8080/v1', key:'本地无需密钥', models:[], tip:'先运行 strata launch，默认端口 8080；支持一键卸载模型'},
  {id:'lmstudio', name:'LM Studio（本地）', base:'http://127.0.0.1:1234/v1', key:'本地无需密钥', models:[], tip:'打开 Local Server'},
  {id:'koboldcpp', name:'KoboldCpp（本地）', base:'http://127.0.0.1:5001/v1', key:'本地无需密钥', models:[], tip:'默认 5001 端口'},
  {id:'llamacpp', name:'llama.cpp（本地）', base:'http://127.0.0.1:8080/v1', key:'本地无需密钥', models:[], tip:'llama-server 默认 8080'},
  {id:'vllm', name:'vLLM（本地）', base:'http://127.0.0.1:8000/v1', key:'本地无需密钥', models:[], tip:'默认 8000 端口'},
];
const providerById = (id) => PROVIDERS.find(p => p.id === id) || PROVIDERS[0];
const shortName = (id) => providerById(id).name.replace(/（[^）]*）|\([^)]*\)/g, '').trim();

let profiles = {}, cfg = {}, groups = [], curProvider = 'generic', filter = 'all', currentModel = '', mCurrent = '';

function api(path, opts) {
  return fetch(path, opts).then(async r => {
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || r.statusText);
    return j;
  });
}
function post(path, body) {
  return api(path, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body || {})});
}
function toast(msg) {
  const t = $('toast'); t.textContent = msg; t.classList.add('show');
  clearTimeout(t._t); t._t = setTimeout(() => t.classList.remove('show'), 2200);
}
function confirmDialog(title, bodyHtml) {
  $('confirmTitle').textContent = title;
  $('confirmBody').innerHTML = bodyHtml;
  $('confirmMask').hidden = false;
  return new Promise(resolve => {
    const done = (v) => { $('confirmMask').hidden = true; $('confirmOk').onclick = null; $('confirmCancel').onclick = null; resolve(v); };
    $('confirmOk').onclick = () => done(true);
    $('confirmCancel').onclick = () => done(false);
  });
}

function renderProviderOptions() {
  $('cfgProviderType').innerHTML = PROVIDERS.map(p => '<option value="' + p.id + '">' + p.name + '</option>').join('');
}
function modelValue() { return $('cfgModel').hidden ? $('cfgModelSel').value : ($('cfgModel').value || '').trim(); }
function fillModelSelect(models, current) {
  const sel = $('cfgModelSel');
  const arr = models || [];
  const cur = (current === undefined ? modelValue() : (current || '')).trim();
  sel.innerHTML = '';
  const add = (v, label) => { const o = document.createElement('option'); o.value = v; o.textContent = label || v; sel.appendChild(o); };
  arr.forEach(m => add(m));
  if (!arr.length) add('', '（尚未检测，点右侧按钮拉取）');
  if (cur && !arr.includes(cur)) add(cur, cur + '（当前）');
  add('__custom__', '手动输入…');
  sel.value = cur && (arr.includes(cur) || !arr.length) ? cur : (arr.length ? arr[0] : '');
  $('cfgModel').hidden = sel.value !== '__custom__';
}
function applyProvider(id, seed) {
  const p = providerById(id);
  curProvider = p.id;
  $('cfgProviderType').value = p.id;
  if (seed && !profiles[p.id]) profiles[p.id] = seed;
  const saved = profiles[p.id] || {};
  $('cfgBase').value = saved.base_url !== undefined ? saved.base_url : p.base;
  $('cfgBase').placeholder = p.base || 'https://你的网关地址/v1';
  $('cfgKey').value = saved.api_key || '';
  $('cfgKey').placeholder = p.key;
  $('provTip').textContent = p.tip;
  fillModelSelect(p.models || [], saved.model || (p.models || [])[0] || '');
}

async function loadAll() {
  try {
    const [c, m] = await Promise.all([api('/api/config'), post('/api/models/all', {})]);
    cfg = c; profiles = c.profiles || {};
    groups = m.groups || [];
    mCurrent = m.current || '';
    currentModel = m.current_model || c.model || '';
    if (filter !== 'all' && !groups.some(g => g.id === filter)) filter = 'all';
    renderProviderOptions();
    renderConnections();
    $('connHint').textContent = groups.length + ' 个连接 · ' + groups.reduce((n, g) => n + (g.models || []).length, 0) + ' 个模型';
    applyProvider(groups.find(g => g.id === m.current)?.id || cfg.provider || 'generic', null);
  } catch (e) {
    $('connList').innerHTML = '<div class="conn-empty">读取失败：' + e.message + '</div>';
  }
}

function renderConnections() {
  const tabs = $('connTabs'), box = $('connList');
  tabs.innerHTML = '';
  const addTab = (id, label, count) => {
    const b = document.createElement('button');
    b.className = 'conn-tab' + (filter === id ? ' active' : '');
    b.innerHTML = '<span></span><i></i>';
    b.querySelector('span').textContent = label;
    b.querySelector('i').textContent = count;
    b.onclick = () => { filter = id; renderConnections(); };
    tabs.appendChild(b);
  };
  addTab('all', '全部', groups.reduce((n, g) => n + (g.models || []).length, 0));
  groups.forEach(g => addTab(g.id, shortName(g.id), (g.models || []).length));

  box.innerHTML = '';
  const shown = filter === 'all' ? groups : groups.filter(g => g.id === filter);
  if (!shown.length) {
    box.innerHTML = '<div class="conn-empty">还没有已配置的接口，点右上角「新增接口」</div>';
    return;
  }
  shown.forEach(g => {
    const row = document.createElement('div');
    row.className = 'conn-row';
    row.innerHTML = '<div class="conn-main"><span class="conn-name"></span><span class="conn-host"></span>'
      + '<span class="conn-quota" hidden></span></div>'
      + '<span class="conn-badge ' + (g.ok ? 'on' : 'off') + '"></span>'
      + '<span class="conn-ms"></span><span class="conn-models"></span>'
      + '<div class="conn-ops"><button class="mini-btn" data-op="test">测试</button>'
      + '<button class="mini-btn" data-op="edit">编辑</button>'
      + '<button class="mini-btn danger" data-op="del">删除</button></div>';
    row.querySelector('.conn-name').textContent = shortName(g.id);
    row.querySelector('.conn-host').textContent = g.base_url;
    loadConnQuota(g.id === 'current' ? (mCurrent || '') : g.id, row.querySelector('.conn-quota'));
    const badge = row.querySelector('.conn-badge');
    badge.textContent = g.ok ? '已连接' : '连接失败';
    badge.title = g.message || '';
    row.querySelector('.conn-ms').textContent = g.ms ? g.ms + 'ms' : '';
    row.querySelector('.conn-models').textContent = (g.models || []).length + ' 个模型';
    row.querySelector('[data-op="test"]').onclick = async () => {
      const p = profiles[g.id] || {};
      const r = await post('/api/test', {base_url:g.base_url, api_key:p.api_key || '', model:p.model || ''});
      toast(r.ok ? (shortName(g.id) + ' 连接正常') : (r.message || '连接失败').slice(0, 90));
    };
    row.querySelector('[data-op="edit"]').onclick = () => openEdit(g);
    row.querySelector('[data-op="del"]').onclick = async () => {
      const pid = g.id === 'current' ? mCurrent : g.id;
      if (!pid) return toast('该连接尚未保存，无法删除');
      if (!await confirmDialog('删除连接', '确定删除「' + shortName(g.id) + '」这个接口配置？<br><span class="hint">只删除本机保存的连接记录，不影响接口服务商。不可恢复。</span>')) return;
      try {
        const r = await post('/api/config/delete_profile', {id: pid});
        if (!r.ok) throw new Error(r.message || '删除失败');
        toast('已删除 ' + shortName(g.id));
        loadAll();
      } catch (e) { toast(e.message || '删除失败'); }
    };
    box.appendChild(row);
  });
}
/* 每行显示该接口 Key 的已用 / 剩余额度（接口不支持就保持隐藏） */
function fmtQuotaNum(v, type) {
  if (v == null || isNaN(v)) return '—';
  if (type === 'TOKENS') return Math.round(v).toLocaleString('zh-CN');
  return Number(v).toLocaleString('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
}
async function loadConnQuota(pid, el) {
  try {
    const r = await api('/api/quota?pid=' + encodeURIComponent(pid));
    if (!r || !r.success) return;
    const type = r.display_type || 'USD';
    const sym = type === 'TOKENS' ? '' : (r.symbol != null ? r.symbol : '$');
    const unit = type === 'TOKENS' ? ' 代币' : '';
    const part = [];
    if (r.used != null) part.push('已用 ' + sym + fmtQuotaNum(r.used, type) + unit);
    if (r.remaining != null) part.push('剩余 ' + sym + fmtQuotaNum(r.remaining, type) + unit);
    if (!part.length) return;
    el.textContent = part.join(' · ');
    el.title = r.total != null ? '总额度 ' + sym + fmtQuotaNum(r.total, type) + unit : (r.note || '');
    el.hidden = false;
  } catch (e) {}
}
/* 带 mode 参数时本窗口只当编辑对话框用：没有列表/顶栏，保存或取消后直接关闭 */
const FORM_MODE = new URLSearchParams(location.search).get('mode') || '';
function closeConnWindow() {
  if (window.pywebview && window.pywebview.api && window.pywebview.api.close_connections)
    window.pywebview.api.close_connections();
}
function showEditor() { $('editCard').hidden = false; }
function hideEditor() { $('editCard').hidden = true; }
function openEdit(g) {
  applyProvider(g.id, null);
  const p = profiles[g.id] || {};
  $('cfgBase').value = g.base_url;
  $('cfgKey').value = p.api_key || '';
  fillModelSelect(g.models || [], p.model || (g.id === mCurrent ? currentModel : ''));
  $('editTitle').textContent = '编辑连接';
  $('editName').textContent = shortName(g.id);
  if (FORM_MODE) $('btnSave').textContent = '确定';
  showEditor();
  $('editCard').scrollIntoView({block: 'center', behavior: 'smooth'});
}
function startAdd() {
  const used = new Set(Object.keys(profiles || {}).filter(id => (profiles[id] || {}).base_url));
  const next = PROVIDERS.find(p => !used.has(p.id)) || PROVIDERS[0];
  applyProvider(next.id, null);
  $('cfgBase').value = ''; $('cfgKey').value = '';
  fillModelSelect([], '');
  $('editTitle').textContent = FORM_MODE ? '新增接口' : '编辑连接';
  $('editName').textContent = '新接口（填好后点保存）';
  if (FORM_MODE) $('btnSave').textContent = '确定';
  showEditor();
  $('cfgBase').focus();
  $('editCard').scrollIntoView({block: 'center', behavior: 'smooth'});
}
function readFields() { return {base_url:$('cfgBase').value.trim(), api_key:$('cfgKey').value.trim(), model:modelValue()}; }
async function detectModels(silent) {
  const base = $('cfgBase').value.trim();
  if (!base) { if (!silent) toast('请先填接口地址'); return; }
  if (!silent) $('modelHint').textContent = '检测中…';
  try {
    const r = await post('/api/models', {base_url:base, api_key:$('cfgKey').value.trim()});
    if (r.ok) {
      fillModelSelect(r.models, modelValue());
      $('modelHint').textContent = '检测到 ' + r.models.length + ' 个模型';
      if (!silent) toast('已拉取 ' + r.models.length + ' 个模型');
    } else {
      $('modelHint').textContent = '检测失败：' + (r.message || '').slice(0, 90);
      if (!silent) toast('检测失败，可手动输入');
    }
  } catch (e) { $('modelHint').textContent = '检测失败：' + e.message; }
}
async function save() {
  const name = modelValue();
  if (!$('cfgBase').value.trim()) return toast('请填写接口地址');
  profiles[curProvider] = readFields();
  const payload = {
    provider:curProvider, profiles:profiles,
    base_url:$('cfgBase').value.trim(), api_key:$('cfgKey').value.trim(), model:name,
    system_prompt:cfg.system_prompt, temperature:cfg.temperature, max_tokens:cfg.max_tokens,
    search_provider:cfg.search_provider, search_api_key:cfg.search_api_key,
    market_urls:cfg.market_urls, max_rounds:cfg.max_rounds,
    bg_mode:cfg.bg_mode, bg_image:cfg.bg_image, bg_clarity:cfg.bg_clarity, bg_frost:cfg.bg_frost,
    panel_alpha:cfg.panel_alpha, perf_pct_mode:cfg.perf_pct_mode, ui_scale:cfg.ui_scale,
    chat_mode:cfg.chat_mode,
    sandbox_retain_days:cfg.sandbox_retain_days, sandbox_max_mb:cfg.sandbox_max_mb,
    sandbox_max_files:cfg.sandbox_max_files,
  };
  await post('/api/config', payload);
  mCurrent = curProvider;
  if (FORM_MODE) {
    toast('已保存');
    setTimeout(closeConnWindow, 450);
  } else {
    toast('已保存，主窗口模型列表会自动同步');
    hideEditor();
    loadAll();
  }
}

$('btnRefresh').onclick = () => loadAll();
$('btnAdd').onclick = () => startAdd();
$('btnCancel').onclick = () => { FORM_MODE ? closeConnWindow() : hideEditor(); };
$('cfgProviderType').onchange = e => applyProvider(e.target.value, null);
$('cfgModelSel').onchange = () => { $('cfgModel').hidden = $('cfgModelSel').value !== '__custom__'; };
$('btnModels').onclick = () => detectModels(false);
$('btnSave').onclick = save;
$('btnTest').onclick = async () => {
  const r = await post('/api/test', collectForTest());
  toast(r.ok ? '连接正常' : (r.message || '连接失败').slice(0, 100));
};
function collectForTest() { return {base_url:$('cfgBase').value.trim(), api_key:$('cfgKey').value.trim(), model:modelValue()}; }

/* 主窗口点「新增接口」/「编辑」会带 mode 参数打开本窗口 */
loadAll().then(() => {
  const q = new URLSearchParams(location.search);
  const mode = q.get('mode');
  if (mode === 'add') startAdd();
  else if (mode === 'edit') {
    const id = q.get('id');
    const g = groups.find(x => x.id === id) || groups.find(x => x.id === 'current' && id === mCurrent);
    if (g) openEdit(g);
  }
});
