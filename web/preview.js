/* 文件预览窗口：按扩展名渲染 Excel 网格 / Word 纸面 / 文本 / 图片 / PDF / HTML */
(() => {
  const $ = id => document.getElementById(id);
  const q = new URLSearchParams(location.search);
  const fid = q.get('id') || '';
  let data = null;
  let curSheet = 0;

  /* ---------- 通用 ---------- */
  function fmtBytes(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1048576).toFixed(1) + ' MB';
  }
  function iconOf(ext) {
    const map = {
      xlsx: ['XLS', '#21a366'], xls: ['XLS', '#21a366'], csv: ['CSV', '#21a366'],
      docx: ['DOC', '#2b7cd3'], doc: ['DOC', '#2b7cd3'],
      pptx: ['PPT', '#d24726'], ppt: ['PPT', '#d24726'],
      pdf: ['PDF', '#d93025'],
      png: ['IMG', '#7b61ff'], jpg: ['IMG', '#7b61ff'], jpeg: ['IMG', '#7b61ff'],
      gif: ['IMG', '#7b61ff'], webp: ['IMG', '#7b61ff'], bmp: ['IMG', '#7b61ff'],
      zip: ['ZIP', '#b8860b'], rar: ['ZIP', '#b8860b'], '7z': ['ZIP', '#b8860b'],
      md: ['MD', '#6b7280'], txt: ['TXT', '#6b7280'], html: ['HTML', '#d24726'],
    };
    return map[ext] || [(ext ? ext.toUpperCase().slice(0, 3) : 'FILE'), '#6b7280'];
  }
  let toastTimer = 0;
  function toast(msg) {
    const el = $('pvToast');
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 2600);
  }
  function colName(n) {
    let s = '';
    n = n + 1;
    while (n > 0) {
      const r = (n - 1) % 26;
      s = String.fromCharCode(65 + r) + s;
      n = Math.floor((n - 1) / 26);
    }
    return s;
  }

  /* ---------- 顶部动作 ---------- */
  async function openNative() {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.open_sandbox_file) {
      try {
        const err = await window.pywebview.api.open_sandbox_file(fid);
        if (err) toast('打不开文件：' + err);
        return;
      } catch (e) { toast('打不开文件：' + (e.message || e)); return; }
    }
    window.open('/api/sandbox/dl?id=' + encodeURIComponent(fid) + '&inline=1', '_blank');
  }
  async function saveAs() {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.save_sandbox_file) {
      try {
        const dest = await window.pywebview.api.save_sandbox_file(fid);
        if (dest) toast('已保存到：' + dest);
        else toast('已取消，或文件已被清理');
      } catch (e) { toast('保存失败：' + (e.message || e)); }
      return;
    }
    const a = document.createElement('a');
    a.href = '/api/sandbox/dl?id=' + encodeURIComponent(fid);
    a.download = (data && data.name) || '沙盒文件';
    a.click();
  }
  $('btnOpen').onclick = openNative;
  $('btnSave').onclick = saveAs;
  $('btnReload').onclick = () => load();

  /* ---------- 渲染：Excel ---------- */
  function cellStyle(td, c) {
    if (c.b) td.style.fontWeight = '700';
    if (c.i) td.style.fontStyle = 'italic';
    if (c.bg) td.style.background = c.bg;
    if (c.c) td.style.color = c.c;
    if (c.al) td.style.textAlign = c.al === 'c' ? 'center' : (c.al === 'r' ? 'right' : 'left');
    if (c.av) td.style.verticalAlign = c.av === 'c' ? 'middle' : c.av;
    td.style.whiteSpace = c.w ? 'pre-wrap' : 'nowrap';
  }
  function sheetTable(sh) {
    const rows = Math.min(sh.rows || 0, 400), cols = Math.min(sh.cols || 0, 60);
    const span = {}, covered = {};
    (sh.merges || []).forEach(m => {
      const [r1, c1, r2, c2] = m;
      span[r1 + ',' + c1] = { rs: r2 - r1 + 1, cs: c2 - c1 + 1 };
      for (let r = r1; r <= r2; r++) {
        for (let c = c1; c <= c2; c++) {
          if (r !== r1 || c !== c1) covered[r + ',' + c] = 1;
        }
      }
    });
    const table = document.createElement('table');
    const cg = document.createElement('colgroup');
    const c0 = document.createElement('col');
    c0.style.width = '46px';
    cg.appendChild(c0);
    for (let c = 0; c < cols; c++) {
      const col = document.createElement('col');
      const w = (sh.colw && sh.colw[c]) ? Math.min(Math.max(sh.colw[c], 48), 280) : 96;
      col.style.width = w + 'px';
      cg.appendChild(col);
    }
    table.appendChild(cg);
    const head = document.createElement('tr');
    head.className = 'colhead';
    const corner = document.createElement('th');
    corner.className = 'corner';
    head.appendChild(corner);
    for (let c = 0; c < cols; c++) {
      const th = document.createElement('th');
      th.textContent = colName(c);
      head.appendChild(th);
    }
    table.appendChild(head);
    for (let r = 0; r < rows; r++) {
      const tr = document.createElement('tr');
      const rh = document.createElement('th');
      rh.className = 'rowhead';
      rh.textContent = r + 1;
      tr.appendChild(rh);
      for (let c = 0; c < cols; c++) {
        const key = r + ',' + c;
        if (covered[key]) continue;
        const td = document.createElement('td');
        const cell = (sh.cells && sh.cells[key]) || {};
        if (cell.v !== undefined && cell.v !== null) td.textContent = String(cell.v);
        if (span[key]) {
          td.rowSpan = Math.min(span[key].rs, rows - r);
          td.colSpan = Math.min(span[key].cs, cols - c);
        }
        cellStyle(td, cell);
        tr.appendChild(td);
      }
      table.appendChild(tr);
    }
    return table;
  }
  function renderSheet() {
    const sheets = data.sheets || [];
    const body = $('pvBody');
    body.innerHTML = '';
    const tabs = $('pvTabs');
    tabs.innerHTML = '';
    if (!sheets.length) {
      body.innerHTML = '<div class="pv-empty"><div class="box"><b>空工作簿</b>没有可显示的表格内容</div></div>';
      tabs.hidden = true;
      return;
    }
    const wrap = document.createElement('div');
    wrap.className = 'sheet-wrap';
    wrap.appendChild(sheetTable(sheets[curSheet] || sheets[0]));
    body.appendChild(wrap);
    if (sheets.length > 1) {
      tabs.hidden = false;
      sheets.forEach((sh, i) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.textContent = sh.name || ('Sheet' + (i + 1));
        b.className = i === curSheet ? 'active' : '';
        b.onclick = () => { curSheet = i; renderSheet(); };
        tabs.appendChild(b);
      });
    } else {
      tabs.hidden = true;
    }
  }

  /* ---------- 渲染：Word ---------- */
  function renderDoc() {
    const body = $('pvBody');
    body.innerHTML = '';
    const wrap = document.createElement('div');
    wrap.className = 'doc-wrap';
    const paper = document.createElement('div');
    paper.className = 'paper';
    let olNum = 0;
    (data.blocks || []).forEach(bk => {
      if (bk.t === 'table') {
        olNum = 0;
        const table = document.createElement('table');
        (bk.rows || []).forEach(row => {
          const tr = document.createElement('tr');
          (row || []).forEach(txt => {
            const td = document.createElement('td');
            td.textContent = txt;
            tr.appendChild(td);
          });
          table.appendChild(tr);
        });
        paper.appendChild(table);
        return;
      }
      const runs = bk.runs || [];
      if (!runs.length) return;
      let el;
      if (bk.h) el = document.createElement('h' + Math.min(Math.max(bk.h, 1), 4));
      else if (bk.li) el = document.createElement('div');
      else el = document.createElement('p');
      runs.forEach(rn => {
        const span = document.createElement('span');
        span.textContent = rn.t;
        if (rn.b) span.style.fontWeight = '700';
        if (rn.i) span.style.fontStyle = 'italic';
        if (rn.u) span.style.textDecoration = 'underline';
        el.appendChild(span);
      });
      if (bk.li) {
        el.className = 'li';
        const mark = document.createElement('i');
        if (bk.li === 'ol') { olNum += 1; mark.textContent = olNum + '.'; }
        else { mark.textContent = '•'; }
        el.prepend(mark);
      } else {
        olNum = 0;
      }
      paper.appendChild(el);
    });
    if (!paper.childNodes.length) {
      body.innerHTML = '<div class="pv-empty"><div class="box"><b>空文档</b>没有可显示的正文内容</div></div>';
      return;
    }
    wrap.appendChild(paper);
    body.appendChild(wrap);
  }

  /* ---------- 渲染：其他 ---------- */
  function renderText() {
    $('pvBody').innerHTML = '';
    const wrap = document.createElement('div');
    wrap.className = 'text-wrap';
    const pre = document.createElement('pre');
    pre.textContent = data.text || '';
    wrap.appendChild(pre);
    $('pvBody').appendChild(wrap);
  }
  function renderImage() {
    $('pvBody').innerHTML = '';
    const wrap = document.createElement('div');
    wrap.className = 'img-wrap';
    const img = document.createElement('img');
    img.src = data.url;
    img.alt = data.name || '图片';
    wrap.appendChild(img);
    $('pvBody').appendChild(wrap);
  }
  function renderFrame(kind) {
    $('pvBody').innerHTML = '';
    const f = document.createElement('iframe');
    f.className = 'pv-frame';
    /* HTML 预览是不可信内容：加 sandbox 隔离，禁止其拿到本机页面的同源权限 */
    if (kind === 'html') f.setAttribute('sandbox', 'allow-scripts');
    f.src = data.url;
    f.title = kind === 'pdf' ? 'PDF 预览' : '网页预览';
    $('pvBody').appendChild(f);
  }
  function renderUnsupported() {
    const body = $('pvBody');
    body.innerHTML = '';
    const d = document.createElement('div');
    d.className = 'pv-empty';
    d.innerHTML = '<div class="box"><b></b><span></span><p class="hint">点右上角「用默认程序打开」可查看或编辑</p>'
      + '<p><button type="button" class="pv-open-btn">用默认程序打开</button></p></div>';
    d.querySelector('b').textContent = '暂不支持内置预览';
    d.querySelector('span').textContent = data.hint || '';
    d.querySelector('.pv-open-btn').onclick = openNative;
    d.querySelector('.pv-open-btn').className = 'pv-open-btn';
    body.appendChild(d);
  }
  function renderError(msg) {
    const body = $('pvBody');
    body.innerHTML = '';
    const d = document.createElement('div');
    d.className = 'pv-empty';
    d.innerHTML = '<div class="box"><b>读取失败</b><span></span></div>';
    d.querySelector('span').textContent = msg || '未知错误';
    body.appendChild(d);
  }

  /* ---------- 主流程 ---------- */
  async function load() {
    $('pvBody').innerHTML = '<div class="pv-loading">正在读取文件…</div>';
    $('pvTabs').hidden = true;
    try {
      const r = await fetch('/api/sandbox/preview?id=' + encodeURIComponent(fid));
      data = await r.json();
    } catch (e) {
      data = { ok: false, message: '读取失败：' + (e.message || e) };
    }
    if (!data || !data.ok) {
      $('pvName').textContent = '文件预览';
      $('pvSub').textContent = '';
      $('btnOpen').disabled = true;
      $('btnSave').disabled = true;
      renderError(data && data.message);
      return;
    }
    $('btnOpen').disabled = false;
    $('btnSave').disabled = false;
    $('pvName').textContent = data.name || '文件预览';
    $('pvSub').textContent = [data.ext ? data.ext.toUpperCase() + ' 文件' : '', fmtBytes(data.size)]
      .filter(Boolean).join(' · ');
    const ic = $('pvIc');
    const info = iconOf(String(data.ext || '').toLowerCase());
    ic.textContent = info[0];
    ic.style.color = info[1];
    ic.style.background = info[1] + '1f';
    if (data.kind === 'sheet') renderSheet();
    else if (data.kind === 'doc') renderDoc();
    else if (data.kind === 'text') renderText();
    else if (data.kind === 'image') renderImage();
    else if (data.kind === 'pdf' || data.kind === 'html') renderFrame(data.kind);
    else renderUnsupported();
  }

  load();
})();
