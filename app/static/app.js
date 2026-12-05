'use strict';
/* 사내 PDF 편집기 화면 */
const TOKEN = new URLSearchParams(location.search).get('t') || '';
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const st = {doc:null, cur:0, zoom:1, fit:true, tool:'select', sel:new Set([0]), anchor:0,
  rect:null, lines:[], active:null, style:null, newAt:null, cands:null, image:null, drag:null, dragPages:null,
  annot:'highlight', ocrTried:false, linesLoading:false};
const stage = $('#stage'), pageEl = $('#page'), pageImg = $('#pageImg'), overlay = $('#overlay'), panel = $('#panel');

// ---------------------------------------------------------------- 서버 호출
let busyTimer = null;
function busy(on, text) {
  clearTimeout(busyTimer);
  if (on) { busyTimer = setTimeout(() => { $('#busyText').textContent = text || '처리 중'; $('#busy').hidden = false; }, 200); }
  else $('#busy').hidden = true;
}
async function api(name, body, busyText) {
  if (busyText) busy(true, busyText);
  try {
    const r = await fetch('/api/' + name, {method: body === undefined ? 'GET' : 'POST',
      headers: {'X-Token': TOKEN, 'Content-Type': 'application/json'}, body: body === undefined ? undefined : JSON.stringify(body)});
    const j = await r.json();
    if (!r.ok) { const e = new Error(j.error || '처리하지 못했습니다.'); e.data = j; throw e; }
    return j;
  } finally { if (busyText) busy(false); }
}
const url = (name, p) => '/api/' + name + '?' + new URLSearchParams({...p, t: TOKEN});
let statusSerial = 0;
function status(msg, err) { statusSerial++; const s = $('#status'); s.textContent = msg; s.className = err ? 'err' : ''; }
async function run(fn) { try { return await fn(); } catch (e) { status(e.message, true); console.error(e); } }

// ---------------------------------------------------------------- 문서 상태 반영
function applyState(s, keepThumbs) {
  const prevCount = st.doc ? st.doc.pages.length : -1, prevVer = st.doc ? st.doc.version : -1;
  st.doc = s.open ? s : null;
  $('#btnPrint').disabled = !st.doc;
  document.title = (s.dirty ? '● ' : '') + (s.name ? s.name + ' - ' : '') + '사내 PDF 편집기';
  $('#empty').hidden = !!st.doc; pageEl.hidden = !st.doc;
  const n = st.doc ? st.doc.pages.length : 0;
  $('#pageCount').textContent = n;
  $('#btnUndo').disabled = !s.undo; $('#btnUndo').title = s.undo ? '실행 취소: ' + s.undo + ' (Ctrl+Z)' : '실행 취소할 작업 없음';
  $('#btnRedo').disabled = !s.redo; $('#btnRedo').title = s.redo ? '다시 실행: ' + s.redo + ' (Ctrl+Y)' : '다시 실행할 작업 없음';
  $('#docInfo').textContent = st.doc ? (s.path || s.name) + (s.dirty ? ' · 저장 안 됨' : '') : '';
  if (!st.doc) { $('#thumbList').innerHTML = ''; renderPanel(); return; }
  st.cur = Math.min(st.cur, n - 1);
  st.sel = new Set([...st.sel].filter(i => i < n)); if (!st.sel.size) st.sel.add(st.cur);
  if (n !== prevCount) buildThumbs(); else if (s.version !== prevVer) refreshThumbs();
  showPage(st.cur, true);
}

// ---------------------------------------------------------------- 썸네일
const io = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) loadThumb(e.target); }), {root: $('#thumbList'), rootMargin: '300px'});
const pageVer = i => (st.doc.pv && st.doc.pv[i] != null) ? st.doc.pv[i] : st.doc.version;
function loadThumb(li) {
  const i = +li.dataset.i, v = pageVer(i);
  if (li.dataset.v == v) return; li.dataset.v = v;
  const im = new Image(); im.alt = (i + 1) + '쪽'; im.draggable = false;
  im.onload = () => { const old = li.querySelector('img,.ph'); old ? old.replaceWith(im) : li.prepend(im); };
  im.src = url('thumb.png', {i, v});
}
function buildThumbs() {
  const ol = $('#thumbList'); ol.innerHTML = '';
  st.doc.pages.forEach((p, i) => {
    const li = document.createElement('li'); li.dataset.i = i; li.draggable = true;
    li.innerHTML = '<div class="ph" style="aspect-ratio:' + p.w + '/' + p.h + '"></div><span class="num">' + (i + 1) + '</span>';
    ol.append(li); io.observe(li);
  });
  markThumbs();
}
function refreshThumbs() { document.querySelectorAll('#thumbList li').forEach(li => { if (li.dataset.v != pageVer(+li.dataset.i)) { delete li.dataset.v; io.unobserve(li); io.observe(li); } }); markThumbs(); }
function markThumbs() {
  document.querySelectorAll('#thumbList li').forEach(li => {
    const i = +li.dataset.i; li.classList.toggle('sel', st.sel.has(i)); li.classList.toggle('cur', i === st.cur);
  });
  const k = st.sel.size; $('#selInfo').textContent = k > 1 ? k + '쪽 선택' : '';
  document.querySelector('[data-page="swap"]').disabled = k !== 2;
}
$('#thumbList').addEventListener('click', e => {
  const li = e.target.closest('li'); if (!li) return; const i = +li.dataset.i;
  if (e.shiftKey) { st.sel = new Set(); const [a, b] = [Math.min(st.anchor, i), Math.max(st.anchor, i)]; for (let k = a; k <= b; k++) st.sel.add(k); }
  else if (e.ctrlKey) { st.sel.has(i) && st.sel.size > 1 ? st.sel.delete(i) : st.sel.add(i); st.anchor = i; }
  else { st.sel = new Set([i]); st.anchor = i; }
  showPage(i);
});
// 끌어서 순서 바꾸기
$('#thumbList').addEventListener('dragstart', e => {
  const li = e.target.closest('li'); if (!li) return; const i = +li.dataset.i;
  st.dragPages = st.sel.has(i) ? [...st.sel].sort((a, b) => a - b) : [i];
  e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', 'pages');
});
function clearDrop() { document.querySelectorAll('.drop-before,.drop-after').forEach(x => x.classList.remove('drop-before', 'drop-after')); }
function dropSlot(e) {
  const li = e.target.closest('#thumbList li'); if (!li) return null;
  const r = li.getBoundingClientRect(), before = e.clientY < r.top + r.height / 2;
  return {li, to: +li.dataset.i + (before ? 0 : 1), before};
}
$('#thumbList').addEventListener('dragover', e => {
  const s = dropSlot(e); if (!s) return; e.preventDefault(); clearDrop();
  s.li.classList.add(s.before ? 'drop-before' : 'drop-after');
});
$('#thumbList').addEventListener('dragleave', e => { if (!e.currentTarget.contains(e.relatedTarget)) clearDrop(); });
$('#thumbList').addEventListener('drop', e => run(async () => {
  e.preventDefault(); e.stopPropagation(); const s = dropSlot(e); clearDrop(); if (!s) return;
  const files = [...(e.dataTransfer.files || [])].filter(f => /\.pdf$/i.test(f.name));
  if (files.length) {   // 다른 PDF를 끌어 놓으면 그 자리에 끼워 넣기
    for (const f of files) applyState(await api('pages', {op: 'insert_pdf', pages: s.to > 0 ? [s.to - 1] : [], data: await readUrl(f)}, 'PDF 끼워 넣는 중'));
    status(files.length + '개 파일을 끼워 넣었습니다.'); return;
  }
  const pages = st.dragPages; st.dragPages = null; if (!pages) return;
  if (pages.includes(s.to) && pages.length === 1) return;
  applyState(await api('pages', {op: 'move', pages, to: s.to}, '페이지 옮기는 중'), true);
  const first = s.to - pages.filter(p => p < s.to).length;
  st.sel = new Set(pages.map((_, k) => first + k)); showPage(first);
  status('페이지 순서를 바꿨습니다. 실행 취소: Ctrl+Z');
}));

// ---------------------------------------------------------------- 페이지 보기
function fitZoom(i = st.cur) { const p = st.doc.pages[i]; return Math.max(0.2, Math.min(4, (stage.clientWidth - 48) / p.w)); }
const pageDpi = z => Math.min(300, Math.round(72 * z * (window.devicePixelRatio || 1)));
// 앞뒤 페이지를 미리 받아 두어 페이지를 넘기면 바로 보이게 한다
const prefetched = new Set();
function prefetchNear() {
  if (!st.doc) return;
  for (const j of [st.cur + 1, st.cur - 1]) {
    if (j < 0 || j >= st.doc.pages.length) continue;
    const u = url('page.png', {i: j, dpi: pageDpi(st.fit ? fitZoom(j) : st.zoom), v: pageVer(j)});
    if (prefetched.has(u)) continue;
    if (prefetched.size > 400) prefetched.clear();
    prefetched.add(u); new Image().src = u;
  }
}
function showPage(i, force) {
  if (!st.doc) return;
  const changed = i !== st.cur; st.cur = Math.max(0, Math.min(i, st.doc.pages.length - 1));
  if (changed) { st.rect = null; st.active = null; st.newAt = null; }
  if (!st.sel.has(st.cur) && !force) { st.sel = new Set([st.cur]); st.anchor = st.cur; }
  $('#pageInput').value = st.cur + 1; markThumbs();
  const li = document.querySelector('#thumbList li[data-i="' + st.cur + '"]'); li && li.scrollIntoView({block: 'nearest'});
  renderPage(); if (changed || force) loadLines(); renderPanel();
}
function renderPage() {
  const p = st.doc.pages[st.cur]; if (st.fit) st.zoom = fitZoom();
  pageEl.style.width = p.w * st.zoom + 'px'; pageEl.style.height = p.h * st.zoom + 'px';
  $('#zoomLabel').textContent = Math.round(st.zoom * 100) + '%';
  const dpi = pageDpi(st.zoom);
  const src = url('page.png', {i: st.cur, dpi, v: pageVer(st.cur)});
  if (pageImg.dataset.src !== src) { const im = new Image(); im.onload = () => { if (pageImg.dataset.want === src) { pageImg.src = src; pageImg.dataset.src = src; prefetchNear(); } }; pageImg.dataset.want = src; im.src = src; }
  drawOverlay();
}
function setZoom(z) { st.fit = false; st.zoom = Math.max(0.2, Math.min(4, z)); renderPage(); }
new ResizeObserver(() => { if (st.doc && st.fit) renderPage(); }).observe(stage);

async function loadLines(force) {
  st.lines = []; st.ocrTried = false;
  if (!st.doc || st.tool !== 'text') { drawOverlay(); return; }
  const cur = st.cur, v = st.doc.version;
  st.linesLoading = true; renderPanelSoft(); status('글자 줄을 읽는 중…');
  const readingStatus = statusSerial;
  const r = await run(() => api('lines?i=' + cur + '&ocr=' + (force ? '1' : 'auto')));
  st.linesLoading = false;
  if (r && cur === st.cur && v === st.doc.version) {
    st.lines = r.lines; st.ocrTried = r.ocr; drawOverlay();
    const n = r.lines.filter(l => l.ocr).length;
    if (readingStatus === statusSerial) status(r.lines.length + '줄을 찾았습니다' + (n ? ' (그림 속 글자 ' + n + '줄 포함)' : '') + '.');
  }
  renderPanelSoft();
}
function renderPanelSoft() { if (st.tool === 'text' && !st.active && !st.newAt) renderPanel(); }
function box(r, cls) {
  const d = document.createElement('div'); d.className = cls; const z = st.zoom;
  Object.assign(d.style, {left: r[0] * z + 'px', top: r[1] * z + 'px', width: (r[2] - r[0]) * z + 'px', height: (r[3] - r[1]) * z + 'px'});
  overlay.append(d); return d;
}
function drawOverlay() {
  overlay.innerHTML = '';
  if (!st.doc) return;
  if (st.tool === 'text') st.lines.forEach((ln, k) => {
    const d = box([ln.bbox[0] - 1, ln.bbox[1] - 1, ln.bbox[2] + 1, ln.bbox[3] + 1], 'line-box' + (ln.ocr ? ' ocr' : '') + (st.active === ln ? ' active' : ''));
    d.title = ln.text; d.onpointerdown = ev => { ev.stopPropagation(); selectLine(ln); };
  });
  if (st.cands) st.cands.filter(c => c.i === st.cur).forEach(c => box(c.rect, 'sel-rect mark'));
  if (st.find?.results) st.find.results.filter(x => x.i === st.cur).forEach(x => box(x.bbox, 'sel-rect find'));
  liveSel = null;
  if (st.rect && (st.tool === 'erase' || st.tool === 'image' || st.tool === 'annot')) selBox(st.rect, st.tool === 'erase' && !st.drag);
  if (st.newAt && st.tool === 'text') box([st.newAt[0], st.newAt[1], st.newAt[0] + 120, st.newAt[1] + 16], 'sel-rect');
}
function toPt(e) { const r = overlay.getBoundingClientRect(); return [(e.clientX - r.left) / st.zoom, (e.clientY - r.top) / st.zoom]; }
// 상자 끌기: 끄는 동안에는 상자 하나만 화면 갱신 주기에 맞춰 옮긴다 (표시층 전체를 다시 그리지 않는다)
let liveSel = null, liveSize = null;
const HANDLES = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];
function selBox(r, editable) {
  const d = box(r, 'sel-rect' + (editable ? ' edit' : ''));
  if (editable) HANDLES.forEach(h => { const k = document.createElement('i'); k.className = 'h ' + h; k.dataset.h = h; d.append(k); });
  liveSel = d; return d;
}
function placeSel(r) {
  if (!liveSel || !liveSel.isConnected) { drawOverlay(); if (!liveSel) return; }
  const z = st.zoom, s = liveSel.style;
  s.left = r[0] * z + 'px'; s.top = r[1] * z + 'px'; s.width = (r[2] - r[0]) * z + 'px'; s.height = (r[3] - r[1]) * z + 'px';
  if (!liveSize) { liveSize = document.createElement('span'); liveSize.className = 'sel-size'; }
  if (!liveSize.isConnected) overlay.append(liveSize);
  liveSize.textContent = Math.round(r[2] - r[0]) + ' × ' + Math.round(r[3] - r[1]) + ' pt';
  liveSize.style.left = r[0] * z + 'px'; liveSize.style.top = Math.max(r[1] * z - 3, 18) + 'px';
}
function dragRect(d, p) {
  const P = st.doc.pages[st.cur], cl = (v, m) => Math.max(0, Math.min(m, v));
  if (d.mode === 'move') {
    const w = d.r0[2] - d.r0[0], h = d.r0[3] - d.r0[1];
    const x = cl(d.r0[0] + p[0] - d.a[0], P.w - w), y = cl(d.r0[1] + p[1] - d.a[1], P.h - h);
    return [x, y, x + w, y + h];
  }
  let r;
  if (d.mode === 'resize') {
    r = [...d.r0]; const h = d.h;
    if (h.includes('w')) r[0] = Math.min(p[0], r[2] - 2);
    if (h.includes('e')) r[2] = Math.max(p[0], r[0] + 2);
    if (h.includes('n')) r[1] = Math.min(p[1], r[3] - 2);
    if (h.includes('s')) r[3] = Math.max(p[1], r[1] + 2);
  } else {
    const a = d.a; r = [Math.min(a[0], p[0]), Math.min(a[1], p[1]), Math.max(a[0], p[0]), Math.max(a[1], p[1])];
    if (st.tool === 'image' && st.image) {               // 이미지 비율 유지
      const w = r[2] - r[0], h = w * st.image.h / st.image.w; r = [r[0], a[1] <= p[1] ? a[1] : a[1] - h, r[2], (a[1] <= p[1] ? a[1] : a[1] - h) + h];
    }
  }
  return [cl(r[0], P.w), cl(r[1], P.h), cl(r[2], P.w), cl(r[3], P.h)];
}
function dragLoop() {
  const d = st.drag; if (!d) return;
  const S = stage.getBoundingClientRect(), m = 28;            // 화면 끝까지 끌면 저절로 스크롤
  const vx = d.x < S.left + m ? d.x - (S.left + m) : d.x > S.right - m ? d.x - (S.right - m) : 0;
  const vy = d.y < S.top + m ? d.y - (S.top + m) : d.y > S.bottom - m ? d.y - (S.bottom - m) : 0;
  if (vx || vy) stage.scrollBy(Math.max(-24, Math.min(24, vx * 0.6)), Math.max(-24, Math.min(24, vy * 0.6)));
  const R = overlay.getBoundingClientRect(), p = [(d.x - R.left) / st.zoom, (d.y - R.top) / st.zoom], key = p.join();
  if (key !== d.key) { d.key = key; st.rect = dragRect(d, p); placeSel(st.rect); }
  d.raf = requestAnimationFrame(dragLoop);
}
overlay.addEventListener('pointerdown', e => {
  if (!st.doc || e.button !== 0) return;
  const p = toPt(e);
  if (st.tool === 'text') { st.active = null; st.newAt = p; drawOverlay(); renderPanel(); setTimeout(() => $('#newText')?.focus(), 0); return; }
  if (st.tool === 'annot' && st.annot === 'note') { addNote(p); return; }
  if (st.tool !== 'erase' && st.tool !== 'image' && st.tool !== 'annot') return;
  e.preventDefault();
  const fe = document.activeElement;                       // 입력칸 커서를 풀어 방향키로 상자를 옮길 수 있게 한다
  if (fe && /^(INPUT|TEXTAREA|SELECT)$/.test(fe.tagName)) fe.blur();
  const r = st.rect, h = st.tool === 'erase' && r ? e.target.closest('.h')?.dataset.h : null;
  const inside = st.tool === 'erase' && r && p[0] >= r[0] && p[0] <= r[2] && p[1] >= r[1] && p[1] <= r[3];
  st.drag = {mode: h ? 'resize' : inside ? 'move' : 'new', h, a: p, r0: r ? [...r] : null, x: e.clientX, y: e.clientY, key: ''};
  if (st.drag.mode === 'new') st.rect = [p[0], p[1], p[0], p[1]];
  overlay.setPointerCapture(e.pointerId);
  drawOverlay(); placeSel(st.rect); dragLoop();
});
overlay.addEventListener('pointermove', e => { if (st.drag) { st.drag.x = e.clientX; st.drag.y = e.clientY; } });
const endDrag = () => run(async () => {
  const d = st.drag; if (!d) return;
  cancelAnimationFrame(d.raf); st.drag = null; const a = d.a, r = st.rect;
  const tiny = !r || (r[2] - r[0] < 3 && r[3] - r[1] < 3);
  if (st.tool === 'erase') { if (tiny && d.mode === 'new') st.rect = null; if (d.mode === 'new' || d.key) st.cands = null; drawOverlay(); renderPanel(); return; }
  if (st.tool === 'annot') {
    st.rect = null; drawOverlay(); if (tiny) return;
    applyState(await api('annotate', {i: st.cur, kind: st.annot, rect: r}, '주석 넣는 중'));
    status(({highlight: '형광펜', underline: '밑줄', strike: '취소선', box: '사각형'})[st.annot] + '을 넣었습니다. 실행 취소: Ctrl+Z'); return;
  }
  if (st.tool === 'image') {
    if (!st.image) { st.rect = null; drawOverlay(); status('먼저 오른쪽에서 이미지를 고르세요.', true); return; }
    let rr = r;
    if (tiny) { const P = st.doc.pages[st.cur]; let w = st.image.w * 0.75, h = st.image.h * 0.75, k = Math.min(1, P.w * 0.5 / w, P.h * 0.5 / h);
      rr = [a[0], a[1], a[0] + w * k, a[1] + h * k]; }
    st.rect = null;
    applyState(await api('insert_image', {i: st.cur, rect: rr, data: st.image.data}, '이미지 넣는 중'));
    status('이미지를 넣었습니다. 실행 취소: Ctrl+Z');
  }
});
overlay.addEventListener('pointerup', endDrag);
overlay.addEventListener('pointercancel', endDrag);

// ---------------------------------------------------------------- 도구와 오른쪽 패널
function setTool(t) {
  st.tool = t; st.rect = null; st.active = null; st.newAt = null; if (t !== 'erase') st.cands = null;
  document.querySelectorAll('[data-tool]').forEach(b => b.setAttribute('aria-checked', b.dataset.tool === t));
  stage.className = 'stage tool-' + t; loadLines(); renderPanel();
}
const KEYS = '<ul class="keys"><li><span>선택 · 지우기 · 글자 · 이미지 · 주석</span><span>V · E · T · I · A</span></li><li><span>이전 / 다음 페이지</span><span>PgUp / PgDn</span></li><li><span>실행 취소 / 다시 실행</span><span>Ctrl+Z / Ctrl+Y</span></li><li><span>사본 저장</span><span>Ctrl+S</span></li><li><span>확대 / 축소</span><span>Ctrl+휠</span></li></ul>';
function renderPanel() {
  if (!st.doc) { panel.innerHTML = '<h2>시작하기</h2><p>PDF를 열면 지우기, 글자 고치기, 이미지 넣기, 페이지 편집을 할 수 있습니다.</p>' +
    '<p>여러 PDF에 같은 작업을 한 번에 하려면 “여러 파일”을 쓰세요.</p><div class="actions"><button class="outline" data-cmd="batch">여러 파일 일괄 처리</button><button class="outline" data-cmd="dict">OCR 사전</button></div><hr>' + KEYS; return; }
  ({select: panelSelect, erase: panelErase, text: panelText, image: panelImage, annot: panelAnnot})[st.tool]();
}
function panelSelect() {
  const p = st.doc.pages[st.cur], n = st.doc.pages.length;
  panel.innerHTML = '<h2>' + esc(st.doc.name) + '</h2><p>' + st.doc.pages.length + '쪽 · 현재 ' + (st.cur + 1) + '쪽 (' + Math.round(p.w) + '×' + Math.round(p.h) + 'pt)</p>' +
    '<h3>페이지 편집</h3><p>왼쪽 목록에서 페이지를 끌어 순서를 바꿉니다. Ctrl·Shift로 여러 쪽을 고른 뒤 아래 단추를 쓰세요. 다른 PDF 파일을 목록으로 끌어 놓으면 그 자리에 끼워 넣습니다.</p>' +
    '<hr><h3>용량 줄이기</h3><p>그림 해상도를 화면·인쇄에 충분한 만큼만 남기고 다시 압축합니다.</p>' +
    '<div class="actions"><button class="outline" id="cmpNormal">보통</button><button class="outline" id="cmpStrong">강하게</button></div><div class="result" id="cmpResult"></div>' +
    '<hr><h3>워터마크</h3><div class="row"><label>글자</label><input id="wmText" value="대외비" size="14"></div>' +
    '<div class="row"><label>크기</label><input type="number" id="wmSize" value="72" min="12" max="200"> pt</div>' +
    '<div class="row"><label>진하기</label><input type="range" id="wmOpacity" min="5" max="60" value="22"> <span id="wmOpv">22%</span></div>' +
    '<div class="row"><label>색</label><input type="color" id="wmColor" value="#595959"></div>' +
    '<div class="row"><label>페이지</label><input id="wmPages" value="1-' + n + '" size="10"></div>' +
    '<div class="actions"><button class="outline" id="wmApply">워터마크 넣기</button></div>' +
    '<hr><h3>검색 가능하게 만들기</h3><p>스캔본·그림 PDF의 글자를 인식해 보이지 않는 글자 층을 넣습니다. 검색·복사·형광펜이 됩니다.</p>' +
    '<div class="row"><label>페이지</label><input id="ocrPages" value="1-' + n + '" size="10"></div>' +
    '<div class="actions"><button class="outline" id="ocrApply">글자 인식하기</button><button class="outline" data-cmd="dict" title="자주 틀리는 글자 바로잡기">OCR 사전</button></div><div class="result" id="ocrResult"></div>' +
    '<hr><h3>여러 파일</h3><p>여러 PDF에 같은 표시 지우기·찾아 바꾸기·워터마크 등을 한 번에 하고 사본으로 저장합니다.</p><div class="actions"><button class="outline" data-cmd="batch">여러 파일 일괄 처리</button></div>' +
    '<hr><h3>저장</h3><p>“저장”은 같은 폴더에 “_편집” 사본을 만듭니다. 원본에 덮어쓰면 원본은 백업 폴더에 보관합니다. 암호가 필요하면 저장 메뉴의 “암호 걸어 저장”을 쓰세요.</p>' + KEYS;
  const mb = v => (v / 1048576).toFixed(1) + 'MB';
  const cmp = level => run(async () => {
    const r = await api('compress', {level}, '용량 줄이는 중'); applyState(r);
    const msg = mb(r.before) + ' → ' + mb(r.after) + ' (' + Math.round((1 - r.after / r.before) * 100) + '% 감소)';
    status('용량을 줄였습니다: ' + msg + '. 실행 취소: Ctrl+Z'); const el = $('#cmpResult'); if (el) el.textContent = msg;
  });
  $('#cmpNormal').onclick = () => cmp('normal'); $('#cmpStrong').onclick = () => cmp('strong');
  $('#wmOpacity').oninput = e => { $('#wmOpv').textContent = e.target.value + '%'; };
  $('#wmApply').onclick = () => run(async () => {
    const r = await api('watermark', {text: $('#wmText').value, size: +$('#wmSize').value, opacity: $('#wmOpacity').value / 100, color: $('#wmColor').value, pages: $('#wmPages').value}, '워터마크 넣는 중');
    applyState(r); status(r.count + '쪽에 워터마크를 넣었습니다. 실행 취소: Ctrl+Z');
  });
  $('#ocrApply').onclick = () => run(async () => {
    const r = await api('ocr_layer', {pages: $('#ocrPages').value}, '글자를 인식하는 중 (쪽당 약 1초)');
    applyState(r); const msg = r.count ? r.count + '쪽에서 단어 ' + r.words + '개를 인식했습니다.' : '인식할 쪽이 없습니다. 이미 글자가 들어 있는 쪽은 건너뜁니다.';
    status(msg); const el = $('#ocrResult'); if (el) el.textContent = msg;
  });
}
function panelErase() {
  const n = st.doc.pages.length;
  let h = '<h2>지우기</h2><p>지울 부분을 끌어서 상자로 고르세요. 상자 안의 글자·도형·그림 속 글씨를 지우고, 배경색과 무늬는 주변에 맞춰 살립니다.</p>';
  if (!st.rect) { panel.innerHTML = h + (st.cands ? candHtml() : '') + KEYS; bindCands(); return; }
  const w = st.rect[2] - st.rect[0], hh = st.rect[3] - st.rect[1];
  h += '<p>고른 영역: ' + Math.round(w) + '×' + Math.round(hh) + 'pt. 모서리 점을 끌면 크기, 안쪽을 끌면 위치가 바뀝니다. 방향키로 1pt(Shift는 10pt)씩 옮깁니다.</p>' +
    '<div class="actions"><button class="primary" id="eraseHere">이 페이지에서 지우기 <kbd>Delete</kbd></button><button id="clearRect">선택 해제</button></div>' +
    '<hr><h3>여러 페이지의 같은 위치</h3><p>머리말·바닥글처럼 여러 페이지 같은 자리에 있는 내용을 한 번에 지웁니다.</p>' +
    '<div class="row"><label>페이지</label><input id="erasePages" value="1-' + n + '" size="10"></div>' +
    '<div class="actions"><button class="outline" id="eraseAll">같은 위치 모두 지우기</button></div>' +
    '<hr><h3>같은 표시 찾기</h3><p>상자 안의 로고·워터마크와 같은 모양을 다른 페이지에서 찾습니다. 표시 모양만 지우므로 옆의 글자와 선은 남습니다.</p>' +
    '<div class="row"><label>찾을 곳</label><select id="scope"><option value="near">비슷한 위치</option><option value="page">페이지 전체</option></select></div>' +
    '<div class="row"><label>페이지</label><input id="findPages" value="1-' + n + '" size="10"></div>' +
    '<div class="actions"><button class="outline" id="findMarks">찾기</button></div>' + (st.cands ? candHtml() : '');
  panel.innerHTML = h;
  $('#eraseHere').onclick = eraseHere; $('#clearRect').onclick = () => { st.rect = null; drawOverlay(); renderPanel(); };
  $('#eraseAll').onclick = () => run(async () => {
    const pages = $('#erasePages').value;
    if (!confirm(pages + '쪽의 같은 위치를 지울까요?')) return;
    const r = await api('erase_pages', {rect: st.rect, pages}, '여러 페이지 지우는 중'); st.rect = null; applyState(r);
    status(r.count + '쪽에서 지웠습니다. 실행 취소: Ctrl+Z');
  });
  $('#findMarks').onclick = () => run(async () => {
    const r = await api('find_marks', {i: st.cur, rect: st.rect, scope: $('#scope').value, pages: $('#findPages').value}, '같은 표시를 찾는 중');
    st.cands = r.candidates.map(c => ({...c, on: c.score >= 0.8})).sort((a, b) => (a.score < 0.8) - (b.score < 0.8) || a.i - b.i);
    drawOverlay(); renderPanel();
    [...panel.querySelectorAll('h3')].pop()?.scrollIntoView({block: 'start', behavior: 'smooth'});
    status(st.cands.length + '곳을 찾았습니다. 확인 후 지우세요.');
  });
  bindCands();
}
function candHtml() {
  const on = st.cands.filter(c => c.on).length;
  return '<hr><h3>찾은 표시 ' + st.cands.length + '곳 · 선택 ' + on + '곳</h3><p>점수가 낮은 후보는 선택하지 않았습니다. 그림을 누르면 그 페이지로 갑니다.</p>' +
    '<div class="actions"><button id="candAll">모두 선택</button><button id="candNone">모두 해제</button></div>' +
    '<div class="cands">' + st.cands.map((c, k) => (c.score < 0.8 && (k === 0 || st.cands[k - 1].score >= 0.8) ? '<p class="cands-sep">아래는 모양이 덜 닮은 후보입니다. 그림을 보고 같은 표시일 때만 고르세요.</p>' : '') +
      '<div class="cand' + (c.on ? ' on' : '') + '" data-k="' + k + '"><img src="' + c.img + '" alt=""><div class="meta"><span>' + (c.i + 1) + '쪽</span><span class="' + (c.score < 0.8 ? 'low' : 'muted') + '">' + (c.score < 0.8 ? '확인 필요 ' : '일치 ') + Math.round(c.score * 100) + '</span><input type="checkbox" ' + (c.on ? 'checked' : '') + ' aria-label="' + (c.i + 1) + '쪽 선택"></div></div>').join('') + '</div>' +
    '<div class="actions"><button class="primary" id="eraseCands" ' + (on ? '' : 'disabled') + '>선택한 ' + on + '곳 지우기</button></div>';
}
function bindCands() {
  if (!st.cands || !$('.cands')) return;
  document.querySelectorAll('.cand').forEach(el => {
    const c = st.cands[+el.dataset.k];
    $('input', el).onchange = e => { c.on = e.target.checked; renderPanel(); };
    $('img', el).onclick = () => showPage(c.i);
  });
  $('#candAll').onclick = () => { st.cands.forEach(c => c.on = true); renderPanel(); };
  $('#candNone').onclick = () => { st.cands.forEach(c => c.on = false); renderPanel(); };
  $('#eraseCands').onclick = () => run(async () => {
    const items = st.cands.filter(c => c.on).map(c => ({i: c.i, rect: c.rect}));
    const r = await api('erase_many', {items, mode: 'mark'}, items.length + '곳 지우는 중');
    st.cands = null; st.rect = null; applyState(r); status(r.count + '곳의 표시를 지웠습니다. 실행 취소: Ctrl+Z');
  });
}
async function eraseHere() {
  if (!st.rect) return;
  await run(async () => { const r = await api('erase', {i: st.cur, rect: st.rect}, '지우는 중'); st.rect = null; applyState(r); status('지웠습니다. 실행 취소: Ctrl+Z'); });
}
async function selectLine(ln) {
  st.active = ln; st.newAt = null; st.style = null; drawOverlay(); renderPanel();
  const s = await run(() => api('line_style', {i: st.cur, bbox: ln.bbox, ocr: ln.ocr}));
  if (s && st.active === ln) { st.style = s; renderPanel(); }
}
function panelText() {
  if (st.active) {
    const ln = st.active, s = st.style, n = st.doc.pages.length;
    const prev = $('#lineText');                          // 분석 결과가 늦게 와도 입력 중인 내용은 지킨다
    const kept = prev && prev.dataset.line === String(ln.bbox) ? {v: prev.value, a: prev.selectionStart, b: prev.selectionEnd, f: document.activeElement === prev, fit: $('#fitLine')?.checked, al: $('#align')?.value, ld: $('#learnDict')?.checked, font: $('#lineFont')?.value, size: $('#lineSize')?.dataset.changed === '1' ? $('#lineSize').value : null} : null;
    panel.innerHTML = '<h2>글자 고치기</h2><p>선택한 글자를 고칩니다. 기본값은 원래 글꼴·크기·색입니다. 서로 다른 서식은 나누어 선택합니다.</p>' +
      (ln.ocr ? '<p class="note">그림 속 글자를 자동으로 읽은 줄입니다. 잘못 읽은 글자가 있으면 고친 뒤 적용하세요. 원래 글꼴과 가장 비슷한 글꼴로 다시 씁니다.</p>' : '') +
      '<textarea id="lineText">' + esc(ln.text) + '</textarea>' +
      '<div class="row"><label>맞춘 모양</label><span>' + (s ? '<span class="swatch" style="background:' + s.color + '"></span>' + esc(s.font) + ' · ' + s.size + 'pt' : '<span class="muted">분석 중…</span>') + '</span></div>' +
      (s?.fallback ? '<p class="note">원래 글꼴 ' + esc(s.original_font) + '을 재사용할 수 없어 ' + esc(s.font) + '으로 대체합니다. 아래에서 다른 글꼴을 선택할 수 있습니다.</p>' : '') +
      (s?.estimated ? '<p class="muted">그림·윤곽선 글자의 글꼴과 크기는 추정값입니다.</p>' : '') +
      '<div class="row"><label for="lineFont">글꼴</label><select id="lineFont" ' + (!s ? 'disabled' : '') + '><option value="original">문서 서식 유지' + (s ? ' (' + esc(s.font) + ')' : '') + '</option>' + (s?.fonts || []).map(f => '<option value="' + esc(f.id) + '">' + esc(f.name) + '</option>').join('') + '</select></div>' +
      '<div class="row"><label for="lineSize">크기 (pt)</label><input id="lineSize" type="number" required min="1" max="300" step="any" value="' + (s ? s.size : '') + '" ' + (!s ? 'disabled' : '') + '></div>' +
      '<button id="resetLineStyle" ' + (!s ? 'disabled' : '') + '>문서 서식으로 되돌리기</button>' +
      '<div class="row"><label>정렬</label><select id="align"><option value="auto">자동' + (s ? ' (' + ({left: '왼쪽', center: '가운데', right: '오른쪽'})[s.align] + ')' : '') + '</option><option value="left">왼쪽</option><option value="center">가운데</option><option value="right">오른쪽</option></select></div>' +
      '<label class="check"><input type="checkbox" id="fitLine" checked> 영역 안에 맞추기 (표 안 또는 원래 줄 폭, 넘칠 때만 크기 축소)</label><p class="muted">Shift+Enter로 줄을 나눕니다. 다음 줄이나 표 테두리를 넘으면 적용하지 않습니다.</p>' +
      (ln.ocr ? '<label class="check"><input type="checkbox" id="learnDict"><span>고친 단어를 OCR 사전에 기억<br><small class="muted">잘못 읽은 글자를 바로잡을 때만 켜세요. 다음부터 자동으로 바로잡습니다.</small></span></label>' : '') +
      '<div class="actions"><button class="primary" id="applyLine" ' + (!s ? 'disabled' : '') + '>적용 <kbd>Enter</kbd></button><button class="danger" id="deleteLine">줄 삭제</button><button id="cancelLine">취소 <kbd>Esc</kbd></button></div>' +
      (ln.ocr ? '' : '<hr><h3>여러 페이지 같은 자리</h3><p>바닥글·머리말처럼 다른 페이지의 같은 자리에 있는 같은 글자도 함께 바꿉니다.</p>' +
      '<label class="check"><input type="checkbox" id="sameOn"> 다른 페이지도 함께 바꾸기</label>' +
      '<div class="row"><label>페이지</label><input id="samePages" value="1-' + n + '" size="10"></div>' +
      '<label class="check"><input type="checkbox" id="sameAny"> 글자가 달라도 같은 자리면 바꾸기</label>' + '') +
      (ln.digits ? '<hr><h3>쪽번호 다시 매기기</h3><p>이 번호와 같은 자리의 번호를 차례대로 고칩니다. 앞뒤 기호는 그대로 둡니다.</p>' +
        '<div class="row"><label>시작 번호</label><input type="number" id="rnStart" value="' + (st.cur + 1) + '"></div>' +
        '<div class="row"><label>페이지</label><input id="rnRange" value="' + (st.cur + 1) + '-' + n + '" size="10"></div>' +
        '<div class="actions"><button class="outline" id="renumber">다시 매기기</button></div>' : '');
    const ta = $('#lineText'); ta.dataset.line = String(ln.bbox);
    if (kept) {
      ta.value = kept.v; if ($('#fitLine')) $('#fitLine').checked = kept.fit; if (kept.al) $('#align').value = kept.al; if ($('#learnDict')) $('#learnDict').checked = !!kept.ld;
      if (kept.font) $('#lineFont').value = kept.font;
      if (kept.size !== null) { $('#lineSize').value = kept.size; $('#lineSize').dataset.changed = '1'; }
      if (kept.f) { ta.focus(); ta.setSelectionRange(kept.a, kept.b); }
    } else { ta.focus(); ta.select(); }
    $('#lineSize').oninput = () => { $('#lineSize').dataset.changed = '1'; };
    $('#resetLineStyle').onclick = () => { $('#lineFont').value = 'original'; $('#lineSize').value = s.size; delete $('#lineSize').dataset.changed; };
    ta.onkeydown = e => { if (e.isComposing || e.keyCode === 229) return; if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); applyLine(); } if (e.key === 'Escape') cancelLine(); };
    $('#applyLine').onclick = () => applyLine(); $('#cancelLine').onclick = cancelLine;
    $('#deleteLine').onclick = () => applyLine('');
    if (ln.digits) $('#renumber').onclick = () => run(async () => {
      const r = await api('renumber', {i: st.cur, bbox: ln.bbox, start: +$('#rnStart').value, range: $('#rnRange').value}, '쪽번호 고치는 중');
      st.active = null; applyState(r); status(r.count + '쪽의 번호를 고쳤습니다.');
    });
    return;
  }
  if (st.newAt) {
    panel.innerHTML = '<h2>새 글자 넣기</h2><p>누른 자리에 글자를 넣습니다.</p><textarea id="newText" placeholder="넣을 글자"></textarea>' +
      '<div class="row"><label>크기</label><input type="number" id="newSize" value="11" min="4" max="96" step="0.5"> pt</div>' +
      '<div class="row"><label>색</label><input type="color" id="newColor" value="#000000"></div>' +
      '<div class="actions"><button class="primary" id="addText">넣기</button><button id="cancelNew">취소</button></div>';
    $('#addText').onclick = () => run(async () => {
      const text = $('#newText').value; if (!text.trim()) return;
      const r = await api('add_text', {i: st.cur, rect: [st.newAt[0], st.newAt[1], st.newAt[0] + 1, st.newAt[1] + 1], text, size: +$('#newSize').value, color: $('#newColor').value}, '글자 넣는 중');
      st.newAt = null; applyState(r); status('글자를 넣었습니다.');
    });
    $('#cancelNew').onclick = () => { st.newAt = null; drawOverlay(); renderPanel(); };
    return;
  }
  panel.innerHTML = '<h2>글자</h2><p>페이지의 글자 줄에 마우스를 올리면 테두리가 보입니다. 줄을 누르면 고치거나 지울 수 있고, 빈 곳을 누르면 새 글자를 넣습니다.</p>' +
    '<p>점선 줄은 그림 속 글자를 자동으로 읽은 줄입니다. 그림이 많은 페이지는 열 때 자동으로 읽습니다.</p>' +
    (st.linesLoading ? '<p class="muted">글자 줄을 읽는 중…</p>' : '<div class="actions"><button class="outline" id="ocrNow">' + (st.ocrTried ? '그림 속 글자 다시 읽기' : '그림 속 글자도 읽기') + '</button><button class="outline" data-cmd="dict" title="자주 틀리는 글자 바로잡기">OCR 사전</button></div>') +
    '<hr><h3>찾아 바꾸기 <kbd>Ctrl+F</kbd></h3><p>문서의 글자 층에서 찾습니다. 띄어쓰기가 조금 달라도 찾습니다. 그림으로만 된 글자는 “검색 가능하게 만들기” 뒤에 찾을 수 있습니다.</p>' +
    '<div class="row"><label>찾을 글자</label><input id="findQ" size="16" value="' + esc(st.find?.q || '') + '"></div>' +
    '<div class="row"><label>바꿀 글자</label><input id="findR" size="16" value="' + esc(st.find?.r || '') + '"></div>' +
    '<div class="row"><label>페이지</label><input id="findPages" value="' + esc(st.find?.pages || ('1-' + st.doc.pages.length)) + '" size="10"></div>' +
    '<div class="actions"><button class="outline" id="findGo">찾기</button></div>' + findResultsHtml() + KEYS;
  const b = $('#ocrNow'); if (b) b.onclick = () => loadLines(true);
  bindFind();
}

function findResultsHtml() {
  const f = st.find; if (!f || !f.results) return '';
  if (!f.results.length) return '<p class="result">찾은 곳이 없습니다.</p>';
  const on = f.results.filter(x => x.on).length;
  const hi = t => esc(t).split(esc(f.q)).join('<mark>' + esc(f.q) + '</mark>');
  return '<p class="result">' + f.results.length + '곳 찾음' + (f.more ? ' (500곳까지 표시)' : '') + ' · 선택 ' + on + '곳</p>' +
    '<ul class="finds">' + f.results.map((x, k) => '<li data-k="' + k + '"><input type="checkbox" ' + (x.on ? 'checked' : '') + '><span class="pg">' + (x.i + 1) + '쪽</span><span class="tx">' + hi(x.text) + '</span></li>').join('') + '</ul>' +
    '<label class="check"><input type="checkbox" id="findFit"> 길어지면 원래 줄 너비 안에 맞추기</label>' +
    '<div class="actions"><button class="primary" id="replGo" ' + (on ? '' : 'disabled') + '>선택한 ' + on + '곳 바꾸기</button></div>';
}
function bindFind() {
  const q = $('#findQ'); if (!q) return;
  const keep = () => { st.find = {...(st.find || {}), q: $('#findQ').value, r: $('#findR').value, pages: $('#findPages').value}; };
  ['#findQ', '#findR', '#findPages'].forEach(s => $(s).oninput = keep);
  q.onkeydown = e => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); $('#findGo').click(); } };
  $('#findGo').onclick = () => run(async () => {
    keep(); if (!st.find.q.trim()) { status('찾을 글자를 쓰세요.', true); return; }
    const r = await api('find_text', {query: st.find.q, pages: st.find.pages}, '찾는 중');
    st.find.results = r.results.map(x => ({...x, on: true})); st.find.more = r.more; renderPanel(); drawOverlay();
    status(r.results.length + '곳을 찾았습니다.');
  });
  document.querySelectorAll('.finds li').forEach(li => {
    const x = st.find.results[+li.dataset.k];
    $('input', li).onchange = e => { x.on = e.target.checked; renderPanel(); };
    $('.tx', li).onclick = () => { showPage(x.i); st.flash = x; drawOverlay(); };
  });
  const g = $('#replGo'); if (g) g.onclick = () => run(async () => {
    keep(); const items = st.find.results.filter(x => x.on).map(x => ({i: x.i, bbox: x.bbox}));
    if (!confirm(items.length + '곳의 “' + st.find.q + '”을(를) “' + st.find.r + '”(으)로 바꿀까요?')) return;
    const r = await api('replace_text', {query: st.find.q, repl: st.find.r, items, fit: !!$('#findFit')?.checked}, items.length + '곳 바꾸는 중');
    st.find.results = null; applyState(r); status(r.count + '곳을 바꿨습니다. 실행 취소: Ctrl+Z');
  });
}
async function applyLine(text) {
  const ln = st.active; if (!ln) return;
  const value = text ?? $('#lineText').value;
  if (value && !st.style) { status('글꼴 분석이 끝난 뒤 적용해 주세요.'); return; }
  const sizeInput = $('#lineSize');
  if (value && !sizeInput.reportValidity()) return;
  const format = {font_id: $('#lineFont')?.value || 'original', size: sizeInput?.dataset.changed === '1' ? Number(sizeInput.value) : null};
  await run(async () => {
    const same = !ln.ocr && $('#sameOn')?.checked;
    const r = same
      ? await api('edit_same', {i: st.cur, bbox: ln.bbox, text: value, pages: $('#samePages').value, same_text: !$('#sameAny').checked,
          fit: !!$('#fitLine')?.checked, align: $('#align')?.value || 'auto', ...format}, '여러 페이지 고치는 중')
      : await api('edit_line', {i: st.cur, bbox: ln.bbox, text: value, ocr: ln.ocr, fit: !!$('#fitLine')?.checked,
          align: $('#align')?.value || 'auto', learn: !!$('#learnDict')?.checked, ...format}, value ? '글자 고치는 중' : '줄 지우는 중');
    if (same) { st.active = null; applyState(r); status(r.count + '쪽의 같은 자리 글자를 ' + (value ? '고쳤' : '지웠') + '습니다. 실행 취소: Ctrl+Z'); return; }
    st.active = null; applyState(r);
    const learned = (r.learned || []).map(x => x.wrong + ' → ' + (x.right || '(지움)')).join(', ');
    status((value ? '글자를 고쳤습니다.' : '줄을 지웠습니다.') + (r.applied_size ? ' 적용 크기: ' + Number(r.applied_size.toFixed(2)) + 'pt.' : '') + (learned ? ' OCR 사전에 기억: ' + learned + '.' : '') + ' 실행 취소: Ctrl+Z');
  });
}
function cancelLine() { st.active = null; drawOverlay(); renderPanel(); }
function panelImage() {
  panel.innerHTML = '<h2>이미지 넣기</h2><p>이미지를 고른 뒤 페이지에서 넣을 자리를 끌어 정하세요. 한 번만 누르면 원래 크기로 넣습니다. 비율은 유지합니다.</p>' +
    '<div class="actions"><button class="primary" id="pickImage">이미지 고르기</button></div>' +
    (st.image ? '<img class="preview-img" src="' + st.image.data + '" alt=""><p>' + esc(st.image.name) + ' · ' + st.image.w + '×' + st.image.h + 'px</p>' : '') +
    '<p>도장·서명은 배경이 투명한 PNG를 쓰면 자연스럽습니다.</p>';
  $('#pickImage').onclick = () => $('#fileImage').click();
}
const ANNOTS = [['highlight', '형광펜'], ['underline', '밑줄'], ['strike', '취소선'], ['box', '사각형'], ['note', '메모']];
function panelAnnot() {
  panel.innerHTML = '<h2>주석</h2><p>종류를 고른 뒤 페이지에서 끌어 표시합니다. 글자 위를 끌면 단어에 맞춰 칠하고, 그림 속 글자에는 반투명으로 칠합니다.</p>' +
    '<div class="seg">' + ANNOTS.map(([k, v]) => '<button data-annot="' + k + '" aria-pressed="' + (st.annot === k) + '">' + v + '</button>').join('') + '</div>' +
    (st.annot === 'note' ? '<p>메모 내용을 쓰고 붙일 자리를 누르세요.</p><textarea id="noteText" placeholder="메모 내용"></textarea>' : '') +
    '<hr><div class="actions"><button class="danger" id="clearAnnots">이 페이지 주석 모두 지우기</button></div>' +
    '<p class="result">주석은 PDF 표준 주석으로 저장되어 다른 PDF 프로그램에서도 보이고 지울 수 있습니다.</p>';
  document.querySelectorAll('[data-annot]').forEach(b => b.onclick = () => { st.annot = b.dataset.annot; renderPanel(); });
  $('#clearAnnots').onclick = () => run(async () => {
    const r = await api('clear_annots', {i: st.cur}, '주석 지우는 중'); applyState(r); status(r.count + '개 주석을 지웠습니다. 실행 취소: Ctrl+Z');
  });
}
async function addNote(p) {
  const text = $('#noteText')?.value.trim();
  if (!text) { status('먼저 오른쪽에 메모 내용을 쓰세요.', true); $('#noteText')?.focus(); return; }
  await run(async () => { applyState(await api('annotate', {i: st.cur, kind: 'note', point: p, text}, '메모 붙이는 중')); status('메모를 붙였습니다.'); });
}
function readUrl(f) { return new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = () => no(new Error((f.name || '파일') + '을(를) 읽지 못했습니다.')); r.readAsDataURL(f); }); }
$('#fileImage').onchange = e => run(async () => {
  const f = e.target.files[0]; e.target.value = ''; if (!f) return;
  const data = await readUrl(f); const im = new Image(); im.src = data; await im.decode();
  st.image = {data, name: f.name, w: im.naturalWidth, h: im.naturalHeight}; setTool('image');
});

// ---------------------------------------------------------------- 명령
async function openFile(extra) {
  if (st.doc?.dirty && !confirm('저장하지 않은 변경이 있습니다. 새 파일을 열까요?')) return;
  await run(async () => {
    let r;
    try { r = await api('open', extra || {}, '여는 중'); }
    catch (e) { if (e.data?.need_password) { const pw = prompt('암호가 걸린 PDF입니다. 암호를 입력하세요.'); if (pw) return openFile({...e.data, password: pw}); return; } throw e; }
    if (r.cancel) return;
    if (r.need_password) { const pw = prompt('암호가 걸린 PDF입니다. 암호를 입력하세요.'); if (pw) return openFile({path: r.path, password: pw}); return; }
    st.cur = 0; st.sel = new Set([0]); st.cands = null; st.fit = true; st.doc = null; applyState(r); status('열었습니다: ' + r.name);
  });
}
async function openBytes(f, password) {
  if (st.doc?.dirty && !confirm('저장하지 않은 변경이 있습니다. 새 파일을 열까요?')) return;
  await run(async () => {
    const r = await api('open_bytes', {name: f.name, data: await readUrl(f), password}, '여는 중');
    if (r.need_password) { const pw = prompt('암호가 걸린 PDF입니다. 암호를 입력하세요.'); if (pw) return openBytes(f, pw); return; }
    st.cur = 0; st.sel = new Set([0]); st.cands = null; st.fit = true; st.doc = null; applyState(r);
    status('열었습니다: ' + f.name + ' (저장할 때 위치를 고릅니다)');
  });
}
let printing = false;
async function printDocument() {
  if (!st.doc) { status('먼저 PDF를 열어 주세요.', true); return; }
  if (printing) return;
  if (($('#lineText') && $('#lineText').value !== st.active?.text) || $('#newText')?.value) {
    status('입력 중인 글자를 먼저 적용하거나 취소한 뒤 인쇄해 주세요.', true); return;
  }
  printing = true;
  try {
    const result = await api('print', {current: st.cur}, '인쇄 창에서 프린터와 속성을 선택하세요');
    status(result.cancel ? '인쇄를 취소했습니다.' : result.pages + '쪽을 프린터에 전달했습니다. 출력 상태는 Windows 인쇄 대기열에서 확인하세요.');
  } catch (e) { status(e.message, true); }
  finally { printing = false; }
}

async function save(mode, password) {
  if (!st.doc) return;
  if (mode === 'overwrite' && !confirm('원본 파일에 덮어쓸까요? 원본은 백업 폴더에 보관합니다.')) return;
  await run(async () => { const r = await api('save', {mode, password}, '저장하는 중'); if (r.cancel) return; applyState(r); status((password ? '암호를 걸어 저장했습니다: ' : '저장했습니다: ') + r.saved); });
}
function savePassword() {
  if (!st.doc) return;
  const a = prompt('열 때 쓸 암호를 입력하세요.'); if (!a) return;
  const b = prompt('확인을 위해 한 번 더 입력하세요.'); if (a !== b) { status('두 암호가 다릅니다. 다시 시도하세요.', true); return; }
  save('copy', a);
}
async function pageOp(op) {
  if (!st.doc) return; const pages = [...st.sel].sort((a, b) => a - b);
  await run(async () => {
    let r, msg;
    if (op === 'delete') { if (!confirm(pages.length + '쪽을 삭제할까요?')) return; r = await api('pages', {op, pages}, '삭제하는 중'); msg = pages.length + '쪽을 삭제했습니다.'; st.sel = new Set([Math.min(pages[0], r.pages.length - 1)]); st.cur = [...st.sel][0]; }
    else if (op === 'rotate-left' || op === 'rotate-right') { r = await api('pages', {op: 'rotate', pages, angle: op === 'rotate-left' ? -90 : 90}, '회전하는 중'); msg = '회전했습니다.'; }
    else if (op === 'swap') { r = await api('pages', {op, pages}, '바꾸는 중'); msg = pages.map(p => p + 1).join('쪽과 ') + '쪽을 바꿨습니다.'; }
    else if (op === 'duplicate') { r = await api('pages', {op, pages}, '복제하는 중'); msg = '복제했습니다.'; }
    else if (op === 'blank') { r = await api('pages', {op, pages}, '넣는 중'); msg = '빈 페이지를 넣었습니다.'; st.cur = pages[pages.length - 1] + 1; st.sel = new Set([st.cur]); }
    else if (op === 'insert-pdf') { $('#filePdf').click(); return; }
    else if (op === 'extract') { r = await api('pages', {op, pages}, '저장하는 중'); if (r.cancel) return; msg = '따로 저장했습니다: ' + r.saved; }
    applyState(r); status(msg + (op === 'extract' ? '' : ' 실행 취소: Ctrl+Z'));
  });
}
$('#filePdf').onchange = e => run(async () => {
  const files = [...e.target.files]; e.target.value = ''; if (!files.length) return;
  let at = Math.max(...st.sel);
  for (const f of files) {
    const before = st.doc.pages.length;
    applyState(await api('pages', {op: 'insert_pdf', pages: [at], data: await readUrl(f)}, f.name + ' 끼워 넣는 중'));
    at += st.doc.pages.length - before;
  }
  status(files.length + '개 파일을 끼워 넣었습니다.');
});
async function undoRedo(kind) {
  if (!st.doc || !st.doc[kind]) return;
  await run(async () => { const r = await api(kind, {}, kind === 'undo' ? '되돌리는 중' : '다시 하는 중'); st.rect = null; st.active = null; st.cands = null; applyState(r); status((kind === 'undo' ? '실행 취소: ' : '다시 실행: ') + r.label); });
}
const CMDS = {open: () => openFile(), 'save-copy': () => save('copy'), 'save-as': () => save('saveas'), 'save-overwrite': () => save('overwrite'), 'save-password': savePassword,
  batch: openBatch, dict: () => openDict(), print: printDocument,
  undo: () => undoRedo('undo'), redo: () => undoRedo('redo'), prev: () => showPage(st.cur - 1), next: () => showPage(st.cur + 1),
  'zoom-in': () => setZoom(st.zoom * 1.2), 'zoom-out': () => setZoom(st.zoom / 1.2), fit: () => { st.fit = true; renderPage(); }};
document.addEventListener('click', e => {
  const c = e.target.closest('[data-cmd]'); if (c && CMDS[c.dataset.cmd]) { $('#saveMenu').hidden = true; CMDS[c.dataset.cmd](); return; }
  const t = e.target.closest('[data-tool]'); if (t) return setTool(t.dataset.tool);
  const p = e.target.closest('[data-page]'); if (p) return pageOp(p.dataset.page);
  const m = e.target.closest('[data-menu]');
  if (m) { const menu = $('#' + m.dataset.menu), r = m.getBoundingClientRect(); menu.hidden = !menu.hidden; menu.style.left = (r.right - 260) + 'px'; menu.style.top = (r.bottom + 4) + 'px'; return; }
  if (!e.target.closest('.menu')) $('#saveMenu').hidden = true;
});
function goInput() { const v = parseInt($('#pageInput').value, 10); if (v && st.doc && v - 1 !== st.cur) showPage(v - 1); else if (st.doc) $('#pageInput').value = st.cur + 1; }
$('#pageInput').addEventListener('change', goInput);
$('#pageInput').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); goInput(); e.target.select(); } });
stage.addEventListener('wheel', e => { if (e.ctrlKey && st.doc) { e.preventDefault(); setZoom(st.zoom * (e.deltaY < 0 ? 1.1 : 1 / 1.1)); } }, {passive: false});

document.addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'p') {
    e.preventDefault();
    if (!modal.hidden) { status('열린 대화창을 닫은 뒤 인쇄해 주세요.', true); return; }
    return printDocument();
  }
  if (e.isComposing || e.keyCode === 229) return;
  if (!modal.hidden) { if (e.key === 'Escape') closeModal(); return; }        // 대화창이 열려 있으면 편집 단축키를 쓰지 않는다
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
  const k = e.key.toLowerCase();
  if (e.ctrlKey && k === 'o') { e.preventDefault(); return openFile(); }
  if (e.ctrlKey && k === 's') { e.preventDefault(); return save(e.shiftKey ? 'saveas' : 'copy'); }
  if (e.ctrlKey && k === 'f' && st.doc) { e.preventDefault(); st.active = null; st.newAt = null; if (st.tool !== 'text') setTool('text'); else renderPanel(); setTimeout(() => { const q = $('#findQ'); if (q) { q.focus(); q.select(); } }, 50); return; }
  if (typing) return;
  if (e.ctrlKey && (k === 'z' && !e.shiftKey)) { e.preventDefault(); return undoRedo('undo'); }
  if (e.ctrlKey && (k === 'y' || (k === 'z' && e.shiftKey))) { e.preventDefault(); return undoRedo('redo'); }
  if (e.ctrlKey && (k === '=' || k === '+')) { e.preventDefault(); return setZoom(st.zoom * 1.2); }
  if (e.ctrlKey && k === '-') { e.preventDefault(); return setZoom(st.zoom / 1.2); }
  if (e.ctrlKey && k === '0') { e.preventDefault(); st.fit = true; return renderPage(); }
  if (e.ctrlKey || e.altKey) return;
  if (st.tool === 'erase' && st.rect && /^arrow/.test(k) && document.activeElement !== $('#thumbList')) {   // 고른 상자를 방향키로 옮긴다
    e.preventDefault(); const sp = e.shiftKey ? 10 : 1, P = st.doc.pages[st.cur], r = st.rect, w = r[2] - r[0], hh = r[3] - r[1];
    const x = Math.max(0, Math.min(P.w - w, r[0] + (k === 'arrowleft' ? -sp : k === 'arrowright' ? sp : 0)));
    const y = Math.max(0, Math.min(P.h - hh, r[1] + (k === 'arrowup' ? -sp : k === 'arrowdown' ? sp : 0)));
    st.rect = [x, y, x + w, y + hh]; st.cands = null; drawOverlay(); clearTimeout(st.nudgeT); st.nudgeT = setTimeout(renderPanel, 150); return;
  }
  if (k === 'v') setTool('select'); else if (k === 'e') setTool('erase'); else if (k === 't') setTool('text'); else if (k === 'i') setTool('image'); else if (k === 'a') setTool('annot');
  else if (k === 'pagedown' || (k === 'arrowdown' && document.activeElement === $('#thumbList'))) { e.preventDefault(); showPage(st.cur + 1); }
  else if (k === 'pageup' || (k === 'arrowup' && document.activeElement === $('#thumbList'))) { e.preventDefault(); showPage(st.cur - 1); }
  else if (k === 'delete') { if (st.tool === 'erase' && st.rect) eraseHere(); else if (document.activeElement === $('#thumbList')) pageOp('delete'); }
  else if (k === 'escape') { st.rect = null; st.active = null; st.newAt = null; drawOverlay(); renderPanel(); }
});

// 파일 끌어 놓기
stage.addEventListener('dragover', e => { if ([...e.dataTransfer.types].includes('Files')) { e.preventDefault(); stage.classList.add('dragging'); } });
stage.addEventListener('dragleave', () => stage.classList.remove('dragging'));
stage.addEventListener('drop', e => { e.preventDefault(); stage.classList.remove('dragging'); const f = [...e.dataTransfer.files].find(f => /\.pdf$/i.test(f.name)); if (f) openBytes(f); });
// ---------------------------------------------------------------- 대화창 (일괄 처리 · OCR 사전)
const modal = $('#modal'), dlg = $('#dlg');
function showModal(html) { dlg.innerHTML = html; modal.hidden = false; }
function closeModal() {
  if (st.batch.job && st.batch.status && !st.batch.status.finished) return;   // 처리 중에는 닫지 않는다
  modal.hidden = true; dlg.innerHTML = ''; st.dict = null;
}
modal.addEventListener('mousedown', e => { if (e.target === modal) closeModal(); });

const BATCH_OPS = ['marks', 'erase', 'replace', 'delete', 'watermark', 'ocr', 'compress'];
const BATCH_DEFAULT = {marks: false, erase: false, erase_pages: '1-끝', replace: false, query: '', repl: '', fit: false, delete: false, del_pages: '',
  watermark: false, wm_text: '대외비', ocr: false, compress: false, level: 'normal', out: 'same', out_dir: '', merge: false, pw: false, password: ''};
st.batch = {files: [], job: null, status: null, timer: null, lastKey: '', f: {...BATCH_DEFAULT}, presets: [], preset: '', region: null};
function batchForm() {                                   // 입력 중인 값을 기억한다
  const f = st.batch.f, g = id => dlg.querySelector('#' + id);
  if (!g('bStart')) return f;
  for (const k of [...BATCH_OPS, 'fit', 'merge', 'pw']) if (g('b_' + k)) f[k] = g('b_' + k).checked;
  for (const k of ['erase_pages', 'query', 'repl', 'del_pages', 'wm_text', 'level', 'password']) if (g('b_' + k)) f[k] = g('b_' + k).value;
  const o = dlg.querySelector('input[name=bOut]:checked'); if (o) f.out = o.value;
  return f;
}
const baseName = p => String(p || '').split(/[\\/]/).pop();
async function openBatch() {
  const r = await run(() => api('batch_presets')); if (r) st.batch.presets = r.presets;
  renderBatch(); if (st.batch.job && !st.batch.status?.finished) pollBatch();
}
function loadPreset(name) {
  const b = st.batch, p = b.presets.find(x => x.name === name);
  b.preset = name || ''; if (!p) { b.region = null; renderBatch(); return; }
  b.f = {...BATCH_DEFAULT, ...p.f, pw: false, password: ''}; b.region = p.region ? {name: p.name, ...p.region} : null;
  renderBatch(); status('설정을 불러왔습니다: ' + p.name);
}
function renderBatch() {
  const b = st.batch;
  if (b.job && b.status) return renderBatchRun();
  const f = b.f, reg = b.region, hasRect = !!reg || !!(st.doc && st.rect);
  const regNote = reg ? '<p class="note">저장한 설정 “' + esc(reg.name) + '”의 상자(' + Math.round(reg.rect[2] - reg.rect[0]) + '×' + Math.round(reg.rect[3] - reg.rect[1]) + 'pt' +
    (reg.mark ? ', 표시 모양 포함' : '') + ')를 씁니다. 문서를 열지 않아도 됩니다.' + (st.doc && st.rect ? ' <button class="mini outline" id="bUseRect">지금 고른 상자 쓰기</button>' : '') + '</p>' : '';
  const chk = (k, label, dis, extra) => '<label class="check' + (dis ? ' dis' : '') + '"><input type="checkbox" id="b_' + k + '" ' + (f[k] && !dis ? 'checked ' : '') + (dis ? 'disabled' : '') + '> ' + label + '</label>' + (extra || '');
  const row = (label, inner) => '<div class="row opt"><label>' + label + '</label>' + inner + '</div>';
  const files = b.files.map((p, k) => '<li data-k="' + k + '"><span class="nm" title="' + esc(p) + '">' + esc(baseName(p)) + '</span>' +
    '<button class="mini" data-act="up" ' + (k ? '' : 'disabled') + ' aria-label="위로" title="위로 (합칠 때 순서)">↑</button><button class="mini" data-act="rm" aria-label="빼기" title="목록에서 빼기">×</button></li>').join('');
  showModal('<h2>여러 파일 일괄 처리</h2><p>고른 파일마다 아래 작업을 차례로 하고 사본으로 저장합니다. 원본 파일은 바꾸지 않습니다.</p>' +
    '<h3>저장한 설정</h3><div class="row"><select id="bPreset"><option value="">' + (b.presets.length ? '설정 고르기…' : '저장한 설정 없음') + '</option>' +
      b.presets.map(p => '<option value="' + esc(p.name) + '"' + (p.name === b.preset ? ' selected' : '') + '>' + esc(p.name) + '</option>').join('') + '</select>' +
      '<button class="outline mini" id="bPresetSave">지금 설정 저장</button><button class="mini" id="bPresetDel" ' + (b.preset ? '' : 'disabled') + '>삭제</button></div>' +
    '<div class="row"><button class="outline mini" id="bPresetImport">설정 가져오기</button><button class="outline mini" id="bPresetExport" ' + (b.presets.length ? '' : 'disabled') + '>설정 내보내기</button></div>' +
    '<p class="muted small">작업 선택과 지울 상자·표시 모양을 이름 붙여 저장합니다. 암호와 파일 목록은 저장하지 않습니다. 다른 PC로 옮기려면 내보낸 파일을 그 PC에서 가져오세요. 이름이 같은 설정은 가져온 내용으로 바뀝니다.</p>' +
    '<h3>파일 ' + b.files.length + '개</h3>' + (b.files.length ? '<ul class="blist">' + files + '</ul>' : '<p class="muted">아직 고른 파일이 없습니다.</p>') +
    '<div class="actions left"><button class="outline" id="bAdd">파일 추가</button>' + (b.files.length ? '<button id="bClear">모두 빼기</button>' : '') + '</div>' +
    '<h3>작업</h3>' + (hasRect ? regNote : '<p class="note">같은 표시·같은 위치 지우기는 지금 연 문서에서 지우기 도구(E)로 상자를 고르거나, 상자를 담아 저장한 설정을 불러오면 쓸 수 있습니다.</p>') +
    chk('marks', '같은 표시 지우기 <small>고른 상자 속 로고·워터마크와 같은 모양, 일치 80점 이상만</small>', !hasRect) +
    chk('erase', '같은 위치 지우기 <small>고른 상자 자리</small>', !hasRect, hasRect ? row('페이지', '<input id="b_erase_pages" size="10" value="' + esc(f.erase_pages) + '">') : '') +
    chk('replace', '찾아 바꾸기', false, row('찾을 글자', '<input id="b_query" size="16" value="' + esc(f.query) + '">') + row('바꿀 글자', '<input id="b_repl" size="16" value="' + esc(f.repl) + '">') +
      '<label class="check opt"><input type="checkbox" id="b_fit" ' + (f.fit ? 'checked' : '') + '> 길어지면 원래 줄 너비 안에 맞추기</label>') +
    chk('delete', '페이지 삭제', false, row('페이지', '<input id="b_del_pages" size="10" placeholder="예: 1, 끝" value="' + esc(f.del_pages) + '">')) +
    chk('watermark', '워터마크', false, row('글자', '<input id="b_wm_text" size="14" value="' + esc(f.wm_text) + '">')) +
    chk('ocr', '검색 가능하게 만들기 <small>그림 속 글자 인식, OCR 사전 적용</small>', false, '<div class="row opt"><button class="outline mini" id="bDict">OCR 사전 열기</button></div>') +
    chk('compress', '용량 줄이기', false, row('정도', '<select id="b_level"><option value="normal">보통</option><option value="strong"' + (f.level === 'strong' ? ' selected' : '') + '>강하게</option></select>')) +
    '<p class="muted small">페이지는 “1-3, 끝”처럼 씁니다. “끝”은 파일마다 마지막 쪽입니다. 작업은 위에서부터 차례로 합니다.</p>' +
    '<h3>저장</h3>' +
    '<label class="check"><input type="radio" name="bOut" value="same" ' + (f.out !== 'dir' ? 'checked' : '') + '> 원본과 같은 폴더에 “_편집” 사본</label>' +
    '<label class="check"><input type="radio" name="bOut" value="dir" ' + (f.out === 'dir' ? 'checked' : '') + '> 다른 폴더: <span class="muted path" title="' + esc(f.out_dir) + '">' + esc(f.out_dir || '고르지 않음') + '</span></label>' +
    '<div class="row opt"><button class="outline mini" id="bPickDir">폴더 고르기</button></div>' +
    '<label class="check"><input type="checkbox" id="b_merge" ' + (f.merge ? 'checked' : '') + '> 모두 한 파일로 합쳐 저장 <small>목록 순서대로 “합본_날짜.pdf” 하나만 만듭니다</small></label>' +
    '<label class="check"><input type="checkbox" id="b_pw" ' + (f.pw ? 'checked' : '') + '> 암호 걸기</label>' + row('암호', '<input type="password" id="b_password" size="14" value="' + esc(f.password) + '">') +
    '<div class="actions"><button id="bClose">닫기</button><button class="primary" id="bStart" ' + (b.files.length ? '' : 'disabled') + '>' + b.files.length + '개 파일 처리 시작</button></div>');
  dlg.querySelectorAll('input,select').forEach(el => el.addEventListener('change', batchForm));
  $('#bPreset').onchange = e => { batchForm(); loadPreset(e.target.value); };
  $('#bPresetSave').onclick = () => run(async () => {
    const f = batchForm();
    const name = (prompt('설정 이름을 쓰세요 (예: NotebookLM 표시 지우기).', b.preset || '') || '').trim(); if (!name) return;
    if (b.presets.some(p => p.name === name) && name !== b.preset && !confirm('“' + name + '” 설정이 이미 있습니다. 덮어쓸까요?')) return;
    const useRect = !reg && st.doc && st.rect;
    if ((f.marks || f.erase) && !useRect && !reg && !confirm('지울 상자가 없어 같은 표시·같은 위치 지우기는 상자 없이 저장됩니다. 계속할까요?')) return;
    const r = await api('batch_preset_save', {name, f, i: st.cur, rect: useRect ? st.rect : null, keep_region_from: reg ? reg.name : ''}, '설정 저장 중');
    b.presets = r.presets; b.preset = name; const p = b.presets.find(x => x.name === name); b.region = p && p.region ? {name, ...p.region} : null;
    renderBatch(); status('설정을 저장했습니다: ' + name + (b.region ? ' (지울 상자 포함)' : ''));
  });
  $('#bPresetDel').onclick = () => run(async () => {
    if (!b.preset || !confirm('“' + b.preset + '” 설정을 지울까요?')) return;
    const r = await api('batch_preset_delete', {name: b.preset}); b.presets = r.presets; status('설정을 지웠습니다: ' + b.preset);
    b.preset = ''; b.region = null; renderBatch();
  });
  if ($('#bUseRect')) $('#bUseRect').onclick = () => { batchForm(); b.region = null; renderBatch(); };
  $('#bPresetExport').onclick = () => run(async () => {
    batchForm(); const r = await api('batch_preset_export', {}); if (r.cancel) return;
    status('설정 ' + r.count + '개를 내보냈습니다: ' + r.path);
  });
  $('#bPresetImport').onclick = () => run(async () => {
    batchForm(); const r = await api('batch_preset_import', {}, '설정 가져오는 중'); if (r.cancel) return;
    b.presets = r.presets;
    if (b.preset && b.presets.some(p => p.name === b.preset)) loadPreset(b.preset); else renderBatch();
    status('설정을 가져왔습니다: 새로 ' + r.added + '개, 바뀜 ' + r.replaced + '개' + (r.skipped ? ', 형식이 맞지 않아 건너뜀 ' + r.skipped + '개' : '') + '.');
  });
  $('#bAdd').onclick = () => run(async () => {
    batchForm(); const r = await api('batch_pick', {});
    const add = (r.paths || []).filter(p => !b.files.includes(p)); b.files.push(...add); renderBatch();
    if (add.length) status(add.length + '개 파일을 더했습니다.');
  });
  if ($('#bClear')) $('#bClear').onclick = () => { batchForm(); b.files = []; renderBatch(); };
  dlg.querySelectorAll('.blist li').forEach(li => li.onclick = e => {
    const a = e.target.closest('[data-act]'); if (!a) return;
    batchForm(); const k = +li.dataset.k;
    if (a.dataset.act === 'rm') b.files.splice(k, 1); else [b.files[k - 1], b.files[k]] = [b.files[k], b.files[k - 1]];
    renderBatch();
  });
  $('#bPickDir').onclick = () => run(async () => { batchForm(); const r = await api('batch_dir', {}); if (r.path) { f.out_dir = r.path; f.out = 'dir'; } renderBatch(); });
  $('#bDict').onclick = () => { batchForm(); openDict(renderBatch); };
  $('#bClose').onclick = closeModal;
  $('#bStart').onclick = () => run(async () => {
    const f = batchForm();
    if (f.out === 'dir' && !f.out_dir) { status('저장할 폴더를 고르세요.', true); return; }
    if (f.pw && !f.password) { status('암호를 입력하세요.', true); return; }
    if (f.replace && !f.query.trim()) { status('찾을 글자를 쓰세요.', true); return; }
    const ops = {...f, out_dir: f.out === 'dir' ? f.out_dir : '', password: f.pw ? f.password : ''};
    if (!hasRect) { ops.marks = false; ops.erase = false; }
    if (!BATCH_OPS.some(k => ops[k]) && !ops.merge && !ops.password && !confirm('고른 작업이 없습니다. 사본만 저장할까요?')) return;
    const r = await api('batch_start', {files: b.files, ops, i: st.cur, rect: reg ? null : st.rect, preset: reg ? reg.name : ''});
    b.job = r.id; b.status = r; b.lastKey = ''; renderBatch(); pollBatch();
  });
}
function renderBatchRun() {
  const b = st.batch, s = b.status, ok = s.results.filter(r => r.ok).length;
  const res = s.results.map(r => '<li><span class="' + (r.ok ? 'ok' : 'bad') + '">' + (r.ok ? '완료' : '실패') + '</span><span class="nm" title="' + esc(r.out || r.name) + '">' + esc(r.name) +
    '<small>' + esc(r.msg) + (r.out ? ' → ' + esc(baseName(r.out)) : '') + '</small></span>' + (r.out ? '<button class="mini outline" data-out="' + esc(r.out) + '">폴더 열기</button>' : '') + '</li>').join('');
  showModal('<h2>여러 파일 일괄 처리</h2>' +
    '<div class="prog" role="progressbar" aria-valuemin="0" aria-valuemax="' + s.total + '" aria-valuenow="' + s.done + '"><div style="width:' + Math.round(s.done / Math.max(s.total, 1) * 100) + '%"></div></div>' +
    '<p>' + (s.finished ? (s.cancelled ? '취소했습니다. ' : '끝났습니다. ') + '성공 ' + ok + '개 · 실패 ' + (s.results.length - ok) + '개'
      : (s.done + 1) + ' / ' + s.total + '번째 · ' + esc(s.current) + (s.step ? ' · ' + esc(s.step) : '')) + '</p>' +
    (s.error ? '<p class="note">' + esc(s.error) + '</p>' : '') +
    (s.merged ? '<p>합본: ' + esc(baseName(s.merged)) + ' <button class="mini outline" data-out="' + esc(s.merged) + '">폴더 열기</button></p>' : '') +
    (res ? '<ul class="blist res">' + res + '</ul>' : '') +
    '<div class="actions">' + (s.finished ? '<button id="bAgain">다른 작업 하기</button><button class="primary" id="bDone">닫기</button>'
      : '<button class="danger" id="bCancel"' + (s.cancelled ? ' disabled>취소하는 중…' : '>취소') + '</button>') + '</div>');
  dlg.querySelectorAll('[data-out]').forEach(x => x.onclick = () => run(() => api('reveal', {path: x.dataset.out})));
  if (s.finished) {
    $('#bDone').onclick = () => { b.job = null; b.status = null; closeModal(); };
    $('#bAgain').onclick = () => { b.job = null; b.status = null; renderBatch(); };
  } else $('#bCancel').onclick = () => run(async () => {
    if (!confirm('일괄 처리를 멈출까요? 지금 처리 중인 파일은 저장하지 않고, 이미 저장한 파일은 그대로 둡니다.')) return;
    b.status = await api('batch_cancel', {id: b.job}); renderBatch();
  });
}
async function pollBatch() {
  const b = st.batch; clearTimeout(b.timer);
  if (!b.job) return;
  try { b.status = await api('batch_status', {id: b.job}); } catch (e) { status(e.message, true); b.job = null; return; }
  const key = JSON.stringify(b.status);
  if (key !== b.lastKey) { b.lastKey = key; if (!modal.hidden && !st.dict) renderBatch(); }
  if (!b.status.finished) { b.timer = setTimeout(pollBatch, 500); return; }
  const ok = b.status.results.filter(r => r.ok).length;
  status('일괄 처리를 마쳤습니다: 성공 ' + ok + '개, 실패 ' + (b.status.results.length - ok) + '개.', ok < b.status.results.length);
  if (st.doc) run(async () => applyState(await api('state')));
}

async function openDict(back) {
  const r = await run(() => api('ocr_dict')); if (!r) return;
  st.dict = {items: r.items, back}; renderDict();
}
function renderDict() {
  const d = st.dict;
  const list = d.items.map((it, k) => ({...it, k})).reverse();
  showModal('<h2>OCR 사용자 사전</h2><p>그림 속 글자를 읽을 때 자주 틀리는 글자를 바로잡습니다. 그림 속 글자 줄, 검색 가능하게 만들기, 일괄 처리에 자동으로 적용합니다.</p>' +
    '<div class="row"><input id="dW" placeholder="잘못 읽은 글자" size="14"><span class="muted">→</span><input id="dR" placeholder="바른 글자" size="14"><button class="outline" id="dAdd">추가</button></div>' +
    '<p class="muted small">글자 도구에서 그림 속 글자를 고칠 때 “고친 단어를 OCR 사전에 기억”을 켜면 여기에 더해집니다. 바른 글자를 비워 두면 그 글자를 지웁니다.</p>' +
    '<div class="actions left"><button class="outline" id="dImport">가져오기</button><button class="outline" id="dExport" ' + (d.items.length ? '' : 'disabled') + '>내보내기</button></div>' +
    '<p class="muted small">다른 직원과 나누려면 내보내기로 파일을 만들어 보내고, 받은 사람은 가져오기로 합칩니다. 같은 항목은 가져온 내용으로 바뀝니다. 엑셀에서 고치려면 CSV로 내보내세요.</p>' +
    '<div class="row"><input id="dFilter" placeholder="사전에서 찾기" size="20"><span class="muted">' + d.items.length + '개</span></div>' +
    (list.length ? '<ul class="blist dict">' + list.map(it => '<li data-s="' + esc((it.wrong + ' ' + it.right).toLowerCase()) + '"><span class="nm"><b>' + esc(it.wrong) + '</b><span class="muted"> → </span>' +
      (it.right ? esc(it.right) : '<i class="muted">(지움)</i>') + '</span><button class="mini" data-k="' + it.k + '" aria-label="삭제" title="삭제">×</button></li>').join('') + '</ul>'
      : '<p class="muted">아직 등록한 항목이 없습니다.</p>') +
    '<div class="actions"><button class="primary" id="dClose">' + (d.back ? '돌아가기' : '닫기') + '</button></div>');
  const save = async items => {
    const r = await api('ocr_dict_save', {items}); d.items = r.items; renderDict();
    if (st.doc && st.tool === 'text' && st.ocrTried) loadLines(true);        // 지금 페이지의 그림 속 글자를 사전대로 다시 읽는다
  };
  const add = () => run(async () => {
    const w = $('#dW').value.trim(), r = $('#dR').value.trim();
    if (!w) { status('잘못 읽은 글자를 쓰세요.', true); return; }
    await save([...d.items, {wrong: w, right: r}]); status('사전에 더했습니다: ' + w + ' → ' + (r || '(지움)'));
    $('#dW')?.focus();
  });
  $('#dAdd').onclick = add;
  $('#dExport').onclick = () => run(async () => {
    const r = await api('ocr_dict_export', {}); if (r.cancel) return;
    status('사전 ' + r.count + '개를 내보냈습니다: ' + r.path);
  });
  $('#dImport').onclick = () => run(async () => {
    const r = await api('ocr_dict_import', {}, '사전 가져오는 중'); if (r.cancel) return;
    d.items = r.items; renderDict();
    status('사전을 가져왔습니다: 새로 ' + r.added + '개, 바뀜 ' + r.changed + '개' + (r.same ? ', 같음 ' + r.same + '개' : '') + '.');
    if (st.doc && st.tool === 'text' && st.ocrTried) loadLines(true);
  });
  [$('#dW'), $('#dR')].forEach(el => el.onkeydown = e => { if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); add(); } });
  $('#dFilter').oninput = e => { const v = e.target.value.trim().toLowerCase(); dlg.querySelectorAll('.dict li').forEach(li => { li.hidden = !!v && !li.dataset.s.includes(v); }); };
  dlg.querySelectorAll('.dict [data-k]').forEach(x => x.onclick = () => run(() => save(d.items.filter((_, k) => k !== +x.dataset.k))));
  $('#dClose').onclick = () => { const back = d.back; st.dict = null; if (back) back(); else closeModal(); };
  $('#dW').focus();
}

window.addEventListener('beforeunload', e => { if (st.doc?.dirty) { e.preventDefault(); e.returnValue = ''; } });

// 창이 열려 있음을 알리는 신호 (창을 닫으면 프로그램도 끝난다)
setInterval(() => fetch('/api/ping', {method: 'POST', headers: {'X-Token': TOKEN}, body: '{}'}).catch(() => {}), 3000);
fetch('/api/ping', {method: 'POST', headers: {'X-Token': TOKEN}, body: '{"hi":1}'});
// 창을 닫으면 바로 알려 프로그램이 곧바로 끝나게 한다
window.addEventListener('pagehide', () => { try { navigator.sendBeacon('/api/bye?t=' + encodeURIComponent(TOKEN), ''); } catch (e) {} });
setTool('select');
api('state').then(s => { if (s.open) applyState(s); }).catch(() => {});
