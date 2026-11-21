// Online PDF editor. Everything runs in this tab: the file is read with
// pdf.js for display and written with pdf-lib on Download. Nothing is sent
// over the network.
//
// Model: the original bytes of each opened file are kept unchanged. Edits are
// plain objects in PDF user space (points, origin bottom-left), stored per
// page. Every object is an upright box anchored at its bottom-left point
// (x, y), w x h points, turned `rot` degrees counter-clockwise (the page's
// view rotation when it was made), so it reads upright where it was placed.
import * as pdfjsLib from './vendor/pdf.min.mjs';

pdfjsLib.GlobalWorkerOptions.workerSrc = new URL('./vendor/pdf.worker.min.mjs', import.meta.url).href;
const PDFJS_OPTS = {
  cMapUrl: new URL('./vendor/cmaps/', import.meta.url).href,
  cMapPacked: true,
  standardFontDataUrl: new URL('./vendor/standard_fonts/', import.meta.url).href,
  isEvalSupported: false,
  enableXfa: false,
};

const $ = (id) => document.getElementById(id);
const CSS_FONT = {
  sans: 'Helvetica, Arial, "Liberation Sans", sans-serif',
  serif: '"Times New Roman", Times, "Liberation Serif", serif',
  mono: '"Courier New", Courier, "Liberation Mono", monospace',
};
const BASELINE = 0.84;          // baseline position in em for line-height 1 (Arial/Times close enough)
const MAX_CANVAS_PIXELS = 16e6;

const S = {
  sources: [],     // {bytes, js, name}
  pages: [],       // {id, src, idx, rot}
  objs: {},        // pageId -> [obj]
  images: {},      // imgId -> {dataUrl, w, h}
  scale: 1.25,     // CSS px per point
  tool: 'select',
  sel: null,       // {pid, oid}
  undo: [], redo: [],
  name: 'document',
  pendingImage: null,
  dirty: false,
  nextId: 1,
  defaults: { font: 'sans', bold: false, size: 12, color: '#000000' },
};
const views = new Map();        // pageId -> view
const visible = new Set();
let observer = null;
let encoder = null;             // pdf-lib Helvetica, used to check typed characters
let editing = null;             // the open text input

// ------------------------------------------------------------------ helpers
const newId = (p) => p + (S.nextId++);
function status(msg, isError = false) {
  const el = $('ed-status');
  el.textContent = msg || '';
  el.classList.toggle('error', !!isError);
}
function rotv(dx, dy, deg) {      // rotate a screen vector clockwise by deg (y down)
  const r = deg * Math.PI / 180, c = Math.cos(r), s = Math.sin(r);
  return { x: dx * c - dy * s, y: dx * s + dy * c };
}
function normRect(r) {
  return { x: Math.min(r[0], r[2]), y: Math.min(r[1], r[3]), w: Math.abs(r[2] - r[0]), h: Math.abs(r[3] - r[1]) };
}
function hexToRgb01(hex) {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16 & 255) / 255, (n >> 8 & 255) / 255, (n & 255) / 255];
}
function toHex(r, g, b) {
  return '#' + [r, g, b].map((v) => v.toString(16).padStart(2, '0')).join('');
}
function snapshot() { return JSON.stringify({ pages: S.pages, objs: S.objs }); }
function change(fn) {             // every edit goes through here, for undo
  S.undo.push(snapshot());
  if (S.undo.length > 200) S.undo.shift();
  S.redo = [];
  fn();
  S.dirty = true;
  refreshButtons();
}
function pageObjs(pid) { return S.objs[pid] || (S.objs[pid] = []); }
function findObj(pid, oid) { return pageObjs(pid).find((o) => o.id === oid); }
function badChar(text) {          // first character the standard fonts can't write, or null
  if (!encoder) return null;
  try { encoder.encodeText(text); return null; } catch (_) { /* find it below */ }
  for (const ch of text) {
    try { encoder.encodeText(ch); } catch (_) { return ch; }
  }
  return null;
}

// ------------------------------------------------------------------ opening
async function readFile(file) {
  if (!file) return null;
  if (file.size === 0) throw new Error('That file is empty.');
  const bytes = new Uint8Array(await file.arrayBuffer());
  const head = new TextDecoder('latin1').decode(bytes.subarray(0, 1024));
  if (!head.includes('%PDF')) throw new Error('That file is not a PDF.');
  return bytes;
}

async function loadSource(file) {
  const bytes = await readFile(file);
  let js;
  try {
    js = await pdfjsLib.getDocument({ ...PDFJS_OPTS, data: bytes.slice() }).promise;
  } catch (e) {
    if (e && e.name === 'PasswordException') {
      throw new Error('This PDF is password-protected. Protected files can\'t be edited online; the Windows app can open them.');
    }
    throw new Error('This PDF could not be read. It may be damaged.');
  }
  // Check now that it can be written later, not after the user has done work.
  try {
    await PDFLib.PDFDocument.load(bytes, { updateMetadata: false });
  } catch (e) {
    js.destroy();
    if (e && /encrypt/i.test(e.message || e.name || '')) {
      throw new Error('This PDF is protected against changes, so it can\'t be edited online. The Windows app can open it.');
    }
    throw new Error('This PDF can be shown but not edited in the browser. Try the Windows app.');
  }
  return { bytes, js, name: file.name.replace(/\.pdf$/i, '') || 'document' };
}

async function openFile(file) {
  if (!file) return;
  if (S.dirty && !confirm('Open another PDF? Your changes to this one have not been downloaded.')) return;
  status('Opening ' + file.name + '…');
  let src;
  try { src = await loadSource(file); } catch (e) { status(e.message, true); return; }
  for (const s of S.sources) s.js.destroy();
  Object.assign(S, {
    sources: [src], pages: [], objs: {}, images: {}, undo: [], redo: [], sel: null,
    name: src.name, dirty: false, pendingImage: null,
  });
  for (let i = 0; i < src.js.numPages; i++) S.pages.push({ id: newId('p'), src: 0, idx: i, rot: 0 });
  const first = await src.js.getPage(1);
  const vp = first.getViewport({ scale: 1 });
  const avail = Math.max(280, $('ed-work').clientWidth - 48);
  S.scale = Math.max(0.3, Math.min(1.6, avail / vp.width));
  $('ed-drop').hidden = true;
  $('ed-pages').hidden = false;
  document.title = src.name + ' · Online PDF Editor';
  buildPages();
  setTool('select');
  status('');
  refreshButtons();
}

async function mergeFile(file) {
  if (!file || !S.sources.length) return;
  status('Adding ' + file.name + '…');
  let src;
  try { src = await loadSource(file); } catch (e) { status(e.message, true); return; }
  const si = S.sources.push(src) - 1;
  change(() => {
    for (let i = 0; i < src.js.numPages; i++) S.pages.push({ id: newId('p'), src: si, idx: i, rot: 0 });
  });
  buildPages();
  status(`Added ${src.js.numPages} page${src.js.numPages === 1 ? '' : 's'} from ${file.name} at the end.`);
}

// ------------------------------------------------------------------ page views
function buildPages() {
  cancelEditing(false);
  const box = $('ed-pages');
  if (observer) observer.disconnect();
  observer = new IntersectionObserver((entries) => {
    for (const en of entries) {
      const pid = en.target.dataset.pid;
      if (en.isIntersecting) { visible.add(pid); renderPage(pid); } else visible.delete(pid);
    }
  }, { root: null, rootMargin: '800px 0px' });
  const old = new Map(views);
  views.clear();
  visible.clear();
  box.replaceChildren();
  S.pages.forEach((p, n) => {
    const prev = old.get(p.id);
    const v = prev && prev.rot === p.rot ? prev : makeView(p);
    v.rot = p.rot;
    v.label.textContent = `Page ${n + 1} of ${S.pages.length}`;
    v.up.disabled = n === 0;
    v.down.disabled = n === S.pages.length - 1;
    v.del.disabled = S.pages.length === 1;
    views.set(p.id, v);
    box.appendChild(v.wrap);
    layoutView(v);
    observer.observe(v.el);
  });
  for (const [pid, v] of old) if (!views.has(pid) && v.task) v.task.cancel();
  if (S.sel && !views.has(S.sel.pid)) S.sel = null;
  updateFindHits();
}

function makeView(p) {
  const wrap = document.createElement('div');
  wrap.className = 'ed-pagewrap';
  const bar = document.createElement('div');
  bar.className = 'ed-pagebar';
  const label = document.createElement('span');
  const mk = (txt, title, fn, icon = true) => {
    const b = document.createElement('button');
    b.className = 'ed-btn' + (icon ? ' icon' : '');
    b.textContent = txt; b.title = title; b.setAttribute('aria-label', title);
    b.addEventListener('click', fn);
    return b;
  };
  const rl = mk('⟲', 'Rotate left', () => pageOp(p.id, 'rotl'));
  const rr = mk('⟳', 'Rotate right', () => pageOp(p.id, 'rotr'));
  const up = mk('↑', 'Move page up', () => pageOp(p.id, 'up'));
  const down = mk('↓', 'Move page down', () => pageOp(p.id, 'down'));
  const del = mk('Delete', 'Delete page', () => pageOp(p.id, 'del'), false);
  bar.append(label, rl, rr, up, down, del);
  const el = document.createElement('div');
  el.className = 'ed-page';
  el.dataset.pid = p.id;
  const canvas = document.createElement('canvas');
  const hits = document.createElement('div'); hits.className = 'ed-layer ed-hits';
  const finds = document.createElement('div'); finds.className = 'ed-layer'; finds.style.pointerEvents = 'none';
  const objs = document.createElement('div'); objs.className = 'ed-layer ed-objs';
  el.append(canvas, hits, finds, objs);
  wrap.append(bar, el);
  el.dataset.tool = S.tool;
  el.addEventListener('pointerdown', (e) => onPointerDown(e, p.id));
  el.addEventListener('dblclick', (e) => onDoubleClick(e, p.id));
  return { pid: p.id, wrap, el, canvas, hits, finds, objs, label, up, down, del,
           jsPage: null, vp: null, vpDev: null, rendered: false, task: null, lines: null, rot: p.rot };
}

function pageOf(pid) { return S.pages.find((p) => p.id === pid); }
async function jsPageOf(p) { return S.sources[p.src].js.getPage(p.idx + 1); }

function totalRot(v) { return ((v.jsPage.rotate + pageOf(v.pid).rot) % 360 + 360) % 360; }

async function layoutView(v) {
  const p = pageOf(v.pid);
  if (!v.jsPage) v.jsPage = await jsPageOf(p);
  if (!views.has(v.pid)) return;
  v.vp = v.jsPage.getViewport({ scale: S.scale, rotation: totalRot(v) });
  v.el.style.width = v.vp.width + 'px';
  v.el.style.height = v.vp.height + 'px';
  drawObjs(v.pid);
  drawHits(v);
  updateFindHits(v.pid);
}

async function renderPage(pid) {
  const v = views.get(pid);
  if (!v || v.rendered) return;
  if (!v.vp) await layoutView(v);
  v.rendered = true;
  const dpr = Math.min(window.devicePixelRatio || 1, 3);
  let ratio = dpr;
  const area = v.vp.width * v.vp.height * dpr * dpr;
  if (area > MAX_CANVAS_PIXELS) ratio = dpr * Math.sqrt(MAX_CANVAS_PIXELS / area);
  v.vpDev = v.jsPage.getViewport({ scale: S.scale * ratio, rotation: totalRot(v) });
  const c = document.createElement('canvas');
  c.width = Math.floor(v.vpDev.width);
  c.height = Math.floor(v.vpDev.height);
  const ctx = c.getContext('2d', { willReadFrequently: true });
  if (v.task) v.task.cancel();
  v.task = v.jsPage.render({ canvasContext: ctx, viewport: v.vpDev, annotationMode: pdfjsLib.AnnotationMode.ENABLE });
  try {
    await v.task.promise;
  } catch (e) {
    if (e && e.name === 'RenderingCancelledException') return;
    v.rendered = false;
    status('A page could not be drawn. It may be damaged.', true);
    return;
  }
  v.task = null;
  c.setAttribute('aria-label', v.label.textContent);
  c.setAttribute('role', 'img');
  v.canvas.replaceWith(c);
  v.canvas = c;
  if (!v.lines) { await loadLines(v); drawHits(v); }
}

function rerenderAll() {
  for (const v of views.values()) {
    v.rendered = false;
    if (v.task) { v.task.cancel(); v.task = null; }
    layoutView(v);
  }
  for (const pid of visible) renderPage(pid);
}

// ------------------------------------------------------------------ text lines
async function loadLines(v) {
  if (v.lines) return v.lines;
  if (!v.jsPage) v.jsPage = await jsPageOf(pageOf(v.pid));
  const tc = await v.jsPage.getTextContent();
  const items = [];
  for (const it of tc.items) {
    if (!it.str || !it.transform) continue;
    const t = it.transform;
    if (Math.abs(t[1]) > 1e-3 || Math.abs(t[2]) > 1e-3 || t[0] <= 0 || t[3] <= 0) continue;  // only straight, upright text
    items.push({ str: it.str, x: t[4], y: t[5], w: it.width, size: t[3], font: it.fontName, style: tc.styles[it.fontName] });
  }
  items.sort((a, b) => (b.y - a.y) || (a.x - b.x));
  const lines = [];
  for (const it of items) {
    const ln = lines.find((l) => Math.abs(l.y - it.y) < it.size * 0.3 && Math.abs(l.size - it.size) < it.size * 0.35
      && it.x - l.x1 < it.size * 1.2 && it.x > l.x0 - it.size * 0.5);
    if (ln) {
      const gap = it.x - ln.x1;
      if (gap > it.size * 0.15 && !/\s$/.test(ln.text) && !/^\s/.test(it.str)) ln.text += ' ';
      ln.text += it.str;
      ln.x1 = Math.max(ln.x1, it.x + it.w);
      if (!ln.font && it.str.trim()) { ln.font = it.font; ln.style = it.style; }
    } else {
      lines.push({ text: it.str, x0: it.x, x1: it.x + it.w, y: it.y, size: it.size,
                   font: it.str.trim() ? it.font : null, style: it.style });
    }
  }
  v.lines = lines.filter((l) => l.text.trim()).map((l) => ({ ...l, text: l.text.replace(/\s+$/, '').replace(/^\s+/, ''),
    key: Math.round(l.x0) + ':' + Math.round(l.y) }));
  return v.lines;
}

function lineBox(l) { return [l.x0, l.y - l.size * 0.25, l.x1, l.y + l.size * 0.95]; }

function guessFont(v, l) {
  let name = '';
  try { if (l.font && v.jsPage.commonObjs.has(l.font)) name = v.jsPage.commonObjs.get(l.font).name || ''; } catch (_) { /* not loaded */ }
  const fam = (l.style && l.style.fontFamily) || '';
  let font = 'sans';
  if (/courier|mono|consol/i.test(name) || fam === 'monospace') font = 'mono';
  else if (/times|roman|serif|georgia|garamond|cambria|book|minion|palatino/i.test(name.replace(/sans/ig, '')) || fam === 'serif') font = 'serif';
  return { font, bold: /bold|black|heavy|semibold|demi/i.test(name) };
}

function sampleColors(v, box) {    // darkest ink and the background colour around a PDF-space box
  const out = { ink: '#000000', bg: '#ffffff' };
  if (!v.rendered || !v.vpDev) return out;
  try {
    const r = normRect(v.vpDev.convertToViewportRectangle(box));
    const x = Math.max(0, Math.floor(r.x)), y = Math.max(0, Math.floor(r.y));
    const w = Math.min(v.canvas.width - x, Math.ceil(r.w)), h = Math.min(v.canvas.height - y, Math.ceil(r.h));
    if (w < 2 || h < 2) return out;
    const d = v.canvas.getContext('2d', { willReadFrequently: true }).getImageData(x, y, w, h).data;
    let best = 765, ink = null;
    const counts = new Map();
    for (let j = 0; j < h; j++) {
      for (let i = 0; i < w; i++) {
        const k = (j * w + i) * 4;
        const sum = d[k] + d[k + 1] + d[k + 2];
        if (sum < best) { best = sum; ink = [d[k], d[k + 1], d[k + 2]]; }
        if (j === 0 || j === h - 1 || i === 0 || i === w - 1) {
          const key = (d[k] >> 3) + ',' + (d[k + 1] >> 3) + ',' + (d[k + 2] >> 3);
          const c = counts.get(key) || { n: 0, rgb: [d[k], d[k + 1], d[k + 2]] };
          c.n++; counts.set(key, c);
        }
      }
    }
    if (ink && best < 600) out.ink = toHex(...ink);
    let top = null;
    for (const c of counts.values()) if (!top || c.n > top.n) top = c;
    if (top) out.bg = toHex(...top.rgb);
  } catch (_) { /* keep defaults */ }
  return out;
}

function drawHits(v) {
  v.hits.replaceChildren();
  if (!v.lines || !v.vp) return;
  for (const l of v.lines) {
    const r = normRect(v.vp.convertToViewportRectangle(lineBox(l)));
    const d = document.createElement('div');
    d.className = 'ed-hit';
    d.dataset.key = l.key;
    Object.assign(d.style, { left: r.x + 'px', top: r.y + 'px', width: r.w + 'px', height: r.h + 'px' });
    v.hits.appendChild(d);
  }
  v.hits.style.pointerEvents = S.tool === 'edit' ? 'auto' : 'none';
}

// ------------------------------------------------------------------ objects on screen
function anchorView(v, o) {
  const [x, y] = v.vp.convertToViewportPoint(o.x, o.y);
  return { x, y };
}
function objTurn(v, o) { return ((totalRot(v) - o.rot) % 360 + 360) % 360; }

function drawObjs(pid) {
  const v = views.get(pid);
  if (!v || !v.vp) return;
  v.objs.replaceChildren();
  const s = S.scale;
  for (const o of pageObjs(pid)) {
    if (o.type === 'edit') {
      const r = normRect(v.vp.convertToViewportRectangle(o.cover));
      const c = document.createElement('div');
      c.className = 'ed-obj cover';
      Object.assign(c.style, { left: r.x + 'px', top: r.y + 'px', width: r.w + 'px', height: r.h + 'px', background: o.bg, transform: 'none' });
      v.objs.appendChild(c);
    }
    const el = document.createElement('div');
    el.dataset.oid = o.id;
    const a = anchorView(v, o), d = objTurn(v, o);
    if (o.type === 'text' || o.type === 'edit') {
      el.className = 'ed-obj text';
      el.textContent = o.text;
      Object.assign(el.style, {
        fontFamily: CSS_FONT[o.font], fontWeight: o.bold ? '700' : '400', fontSize: (o.size * s) + 'px',
        color: o.color, transform: `translate(${a.x}px, ${a.y}px) rotate(${d}deg) translateY(-${BASELINE}em)`,
      });
    } else {
      el.className = 'ed-obj ' + (o.type === 'img' ? 'img' : 'rect');
      Object.assign(el.style, {
        width: (o.w * s) + 'px', height: (o.h * s) + 'px',
        transform: `translate(${a.x}px, ${a.y}px) rotate(${d}deg) translateY(-${o.h * s}px)`,
      });
      if (o.type === 'img') {
        const img = document.createElement('img');
        img.src = S.images[o.img].dataUrl; img.alt = 'Signature';
        el.appendChild(img);
      } else if (o.type === 'highlight') {
        el.style.background = 'var(--hl)'; el.style.mixBlendMode = 'multiply';
      } else {
        el.style.background = '#ffffff';
      }
    }
    if (S.sel && S.sel.pid === pid && S.sel.oid === o.id) {
      el.classList.add('selected');
      if (o.type === 'img' || o.type === 'highlight' || o.type === 'whiteout') {
        const h = document.createElement('div'); h.className = 'ed-handle'; h.dataset.handle = '1';
        el.appendChild(h);
      }
    }
    v.objs.appendChild(el);
  }
}

function redrawAll() { for (const pid of views.keys()) drawObjs(pid); }

function select(pid, oid) {
  const prev = S.sel;
  S.sel = oid ? { pid, oid } : null;
  if (prev && prev.pid !== pid) drawObjs(prev.pid);
  if (pid) drawObjs(pid);
  showProps();
}

// ------------------------------------------------------------------ tools and input
function setTool(t) {
  if (t !== 'place') S.pendingImage = null;
  cancelEditing(true);
  S.tool = t;
  for (const b of document.querySelectorAll('#ed-tools .tool')) b.setAttribute('aria-pressed', String(b.dataset.tool === t));
  for (const v of views.values()) {
    v.el.dataset.tool = t;
    v.hits.style.pointerEvents = t === 'edit' ? 'auto' : 'none';
  }
  if (t !== 'select') select(null, null);
  showProps();
  if (t === 'edit') status(S.pages.length ? 'Click a line of text to change it. Press Enter when done, Esc to cancel.' : '');
  else if (t === 'place') status('Click on the page where the signature goes. Esc cancels.');
  else status('');
}

function showProps() {
  const o = S.sel && findObj(S.sel.pid, S.sel.oid);
  const textish = o ? (o.type === 'text' || o.type === 'edit') : (S.tool === 'text' || S.tool === 'edit');
  $('ed-props').hidden = !(o || S.tool === 'text');
  for (const id of ['ed-font', 'ed-bold', 'ed-size', 'ed-color']) $(id).closest('label').hidden = !textish;
  $('ed-delete').hidden = !o;
  const src = o && textish ? o : S.defaults;
  $('ed-font').value = src.font; $('ed-bold').checked = !!src.bold;
  $('ed-size').value = Math.round(src.size * 10) / 10; $('ed-color').value = src.color;
}

function propChanged() {
  const vals = { font: $('ed-font').value, bold: $('ed-bold').checked,
                 size: Math.max(4, Math.min(144, parseFloat($('ed-size').value) || 12)), color: $('ed-color').value };
  const o = S.sel && findObj(S.sel.pid, S.sel.oid);
  if (o && (o.type === 'text' || o.type === 'edit')) {
    change(() => Object.assign(o, vals));
    drawObjs(S.sel.pid);
  } else {
    Object.assign(S.defaults, vals);
  }
  if (editing) applyInputStyle(editing.el, { ...editing.obj, ...vals });
}

function viewPoint(e, v) {
  const r = v.el.getBoundingClientRect();
  return { x: e.clientX - r.left, y: e.clientY - r.top };
}

function onPointerDown(e, pid) {
  if (e.button !== 0) return;
  const v = views.get(pid);
  if (!v || !v.vp) return;
  if (editing && editing.el.contains(e.target)) return;
  if (editing) { commitEditing(); }
  const pt = viewPoint(e, v);
  const objEl = e.target.closest('.ed-obj:not(.cover)');
  const tool = S.tool;

  if (tool === 'select') {
    if (!objEl) { select(null, null); return; }
    const o = findObj(pid, objEl.dataset.oid);
    select(pid, o.id);
    startDrag(e, v, o, e.target.dataset.handle ? 'resize' : 'move');
    e.preventDefault();
  } else if (tool === 'edit') {
    if (objEl) {
      const o = findObj(pid, objEl.dataset.oid);
      if (o.type === 'text' || o.type === 'edit') { e.preventDefault(); openEditing(v, o, false); }
      return;
    }
    const hit = e.target.closest('.ed-hit');
    if (!hit) return;
    e.preventDefault();
    const existing = pageObjs(pid).find((o) => o.type === 'edit' && o.key === hit.dataset.key);
    if (existing) { openEditing(v, existing, false); return; }
    const l = v.lines.find((x) => x.key === hit.dataset.key);
    const box = lineBox(l);
    const f = guessFont(v, l);
    const col = sampleColors(v, box);
    const o = { id: newId('o'), type: 'edit', key: l.key, x: l.x0, y: l.y, rot: 0, size: Math.round(l.size * 10) / 10,
                font: f.font, bold: f.bold, color: col.ink, bg: col.bg, text: l.text, orig: l.text,
                cover: [box[0] - 0.5, box[1], box[2] + 0.5, box[3]] };
    openEditing(v, o, true);
  } else if (tool === 'text') {
    if (objEl) {
      const o = findObj(pid, objEl.dataset.oid);
      if (o.type === 'text') { e.preventDefault(); openEditing(v, o, false); return; }
    }
    e.preventDefault();
    const d = S.defaults;
    const [x, y] = v.vp.convertToPdfPoint(pt.x, pt.y + d.size * S.scale * BASELINE);
    const o = { id: newId('o'), type: 'text', x, y, rot: totalRot(v), size: d.size, font: d.font, bold: d.bold, color: d.color, text: '' };
    openEditing(v, o, true);
  } else if (tool === 'highlight' || tool === 'whiteout') {
    e.preventDefault();
    dragRect(e, v, pt, tool);
  } else if (tool === 'place' && S.pendingImage) {
    e.preventDefault();
    const im = S.images[S.pendingImage];
    const w = Math.min(160, v.vp.width / S.scale * 0.4), h = w * im.h / im.w;
    const [x, y] = v.vp.convertToPdfPoint(pt.x, pt.y + h * S.scale);
    const o = { id: newId('o'), type: 'img', img: S.pendingImage, x, y, w, h, rot: totalRot(v) };
    change(() => pageObjs(pid).push(o));
    setTool('select');
    select(pid, o.id);
    status('Signature placed. Drag it to move it, or drag the round handle to resize it.');
  }
}

function onDoubleClick(e, pid) {
  if (S.tool !== 'select') return;
  const objEl = e.target.closest('.ed-obj:not(.cover)');
  if (!objEl) return;
  const o = findObj(pid, objEl.dataset.oid);
  if (o && (o.type === 'text' || o.type === 'edit')) openEditing(views.get(pid), o, false);
}

function startDrag(e, v, o, mode) {
  const el = v.objs.querySelector(`[data-oid="${o.id}"]`);
  const start = { x: e.clientX, y: e.clientY };
  const a0 = anchorView(v, o), d = objTurn(v, o), s = S.scale;
  const base = el.style.transform;
  let moved = false;
  v.el.setPointerCapture(e.pointerId);
  const move = (ev) => {
    const dx = ev.clientX - start.x, dy = ev.clientY - start.y;
    if (!moved && Math.hypot(dx, dy) < 3) return;
    moved = true;
    if (mode === 'move') el.style.transform = `translate(${dx}px, ${dy}px) ` + base;
    else {
      const sz = resized(o, dx, dy, d);
      el.style.width = sz.w * s + 'px'; el.style.height = sz.h * s + 'px';
      const tl = { x: a0.x + rotv(0, -o.h * s, d).x, y: a0.y + rotv(0, -o.h * s, d).y };
      const na = { x: tl.x + rotv(0, sz.h * s, d).x, y: tl.y + rotv(0, sz.h * s, d).y };
      el.style.transform = `translate(${na.x}px, ${na.y}px) rotate(${d}deg) translateY(-${sz.h * s}px)`;
    }
  };
  const up = (ev) => {
    v.el.removeEventListener('pointermove', move);
    v.el.removeEventListener('pointerup', up);
    v.el.removeEventListener('pointercancel', up);
    if (!moved) return;
    const dx = ev.clientX - start.x, dy = ev.clientY - start.y;
    change(() => {
      if (mode === 'move') {
        [o.x, o.y] = v.vp.convertToPdfPoint(a0.x + dx, a0.y + dy);
      } else {
        const sz = resized(o, dx, dy, d);
        const tl = { x: a0.x + rotv(0, -o.h * s, d).x, y: a0.y + rotv(0, -o.h * s, d).y };
        const na = { x: tl.x + rotv(0, sz.h * s, d).x, y: tl.y + rotv(0, sz.h * s, d).y };
        [o.x, o.y] = v.vp.convertToPdfPoint(na.x, na.y);
        o.w = sz.w; o.h = sz.h;
      }
    });
    drawObjs(v.pid);
  };
  v.el.addEventListener('pointermove', move);
  v.el.addEventListener('pointerup', up);
  v.el.addEventListener('pointercancel', up);
}

function resized(o, dx, dy, d) {
  const l = rotv(dx, dy, -d), s = S.scale;
  const w = Math.max(4, o.w + l.x / s);
  const h = o.type === 'img' ? w * o.h / o.w : Math.max(2, o.h + l.y / s);
  return { w, h };
}

function dragRect(e, v, p0, kind) {
  const box = document.createElement('div');
  box.className = 'ed-drag';
  v.objs.appendChild(box);
  v.el.setPointerCapture(e.pointerId);
  let p1 = p0;
  const draw = () => {
    Object.assign(box.style, { left: Math.min(p0.x, p1.x) + 'px', top: Math.min(p0.y, p1.y) + 'px',
      width: Math.abs(p1.x - p0.x) + 'px', height: Math.abs(p1.y - p0.y) + 'px' });
  };
  const move = (ev) => { p1 = viewPoint(ev, v); draw(); };
  const up = () => {
    v.el.removeEventListener('pointermove', move);
    v.el.removeEventListener('pointerup', up);
    v.el.removeEventListener('pointercancel', up);
    box.remove();
    const w = Math.abs(p1.x - p0.x), h = Math.abs(p1.y - p0.y);
    if (w < 4 || h < 4) return;
    const [x, y] = v.vp.convertToPdfPoint(Math.min(p0.x, p1.x), Math.max(p0.y, p1.y));
    const o = { id: newId('o'), type: kind, x, y, w: w / S.scale, h: h / S.scale, rot: totalRot(v) };
    change(() => pageObjs(v.pid).push(o));
    drawObjs(v.pid);
  };
  v.el.addEventListener('pointermove', move);
  v.el.addEventListener('pointerup', up);
  v.el.addEventListener('pointercancel', up);
}

// ------------------------------------------------------------------ typing
function applyInputStyle(el, o) {
  Object.assign(el.style, { fontFamily: CSS_FONT[o.font], fontWeight: o.bold ? '700' : '400',
                            fontSize: (o.size * S.scale) + 'px', color: o.color });
}

function openEditing(v, o, isNew) {
  cancelEditing(true);
  const el = document.createElement('div');
  el.className = 'ed-input';
  el.contentEditable = 'plaintext-only';
  if (el.contentEditable !== 'plaintext-only') el.contentEditable = 'true';
  el.spellcheck = false;
  el.textContent = o.text;
  applyInputStyle(el, o);
  const a = anchorView(v, o);
  el.style.transform = `translate(${a.x}px, ${a.y}px) rotate(${objTurn(v, o)}deg) translateY(-${BASELINE}em)`;
  el.setAttribute('role', 'textbox');
  el.setAttribute('aria-label', 'Text');
  v.objs.appendChild(el);
  const shown = v.objs.querySelector(`[data-oid="${o.id}"]`);
  if (shown) shown.style.visibility = 'hidden';
  editing = { v, obj: o, isNew, el };
  if (o.type === 'edit') select(null, null);
  el.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); commitEditing(); }
    else if (e.key === 'Escape') { e.preventDefault(); cancelEditing(false); }
    e.stopPropagation();
  });
  el.addEventListener('paste', (e) => {
    e.preventDefault();
    const t = (e.clipboardData.getData('text/plain') || '').replace(/\s*[\r\n]+\s*/g, ' ');
    document.execCommand('insertText', false, t);
  });
  el.addEventListener('blur', () => setTimeout(() => { if (editing && editing.el === el) commitEditing(); }, 0));
  el.focus();
  const range = document.createRange();
  range.selectNodeContents(el);
  const sel = window.getSelection();
  sel.removeAllRanges(); sel.addRange(range);
}

function commitEditing() {
  if (!editing) return;
  const { v, obj, isNew, el } = editing;
  const text = el.textContent.replace(/[\r\n]+/g, ' ');
  const bad = badChar(text);
  if (bad) {
    status(`"${bad}" can't be typed online yet: only Latin letters are supported. The Windows app can type it.`, true);
    el.focus();
    return;
  }
  editing = null;
  el.remove();
  const list = pageObjs(v.pid);
  const vals = {};
  if (!$('ed-props').hidden && obj.type === 'text') {
    Object.assign(vals, { font: $('ed-font').value, bold: $('ed-bold').checked,
      size: Math.max(4, Math.min(144, parseFloat($('ed-size').value) || obj.size)), color: $('ed-color').value });
  }
  if (isNew) {
    if (!text.trim() || (obj.type === 'edit' && text === obj.orig)) { drawObjs(v.pid); return; }
    change(() => list.push(Object.assign(obj, vals, { text })));
  } else if (!text.trim() && obj.type === 'text') {
    change(() => list.splice(list.indexOf(obj), 1));
  } else if (text !== obj.text || Object.keys(vals).some((k) => vals[k] !== obj[k])) {
    change(() => Object.assign(obj, vals, { text: text.trim() ? text : '' }));
  }
  status('');
  drawObjs(v.pid);
}

function cancelEditing(commit) {
  if (!editing) return;
  if (commit) { commitEditing(); if (!editing) return; }
  const { v, el } = editing;
  editing = null;
  el.remove();
  drawObjs(v.pid);
  status('');
}

function deleteSelected() {
  if (!S.sel) return;
  const list = pageObjs(S.sel.pid);
  const o = findObj(S.sel.pid, S.sel.oid);
  if (!o) return;
  const pid = S.sel.pid;
  change(() => list.splice(list.indexOf(o), 1));
  select(null, null);
  drawObjs(pid);
}

// ------------------------------------------------------------------ pages
function pageOp(pid, op) {
  const i = S.pages.findIndex((p) => p.id === pid);
  if (i < 0) return;
  if (op === 'del' && S.pages.length === 1) return;
  change(() => {
    const p = S.pages[i];
    if (op === 'rotl') p.rot = (p.rot + 270) % 360;
    else if (op === 'rotr') p.rot = (p.rot + 90) % 360;
    else if (op === 'up' && i > 0) [S.pages[i - 1], S.pages[i]] = [S.pages[i], S.pages[i - 1]];
    else if (op === 'down' && i < S.pages.length - 1) [S.pages[i + 1], S.pages[i]] = [S.pages[i], S.pages[i + 1]];
    else if (op === 'del') { S.pages.splice(i, 1); delete S.objs[pid]; }
  });
  buildPages();
  if (op === 'rotl' || op === 'rotr') { const v = views.get(pid); if (v) { v.rendered = false; v.lines = v.lines; renderPage(pid); } }
}

// ------------------------------------------------------------------ undo / redo
function restore(snap) {
  const before = JSON.stringify(S.pages);
  const st = JSON.parse(snap);
  S.pages = st.pages; S.objs = st.objs; S.sel = null;
  cancelEditing(false);
  if (JSON.stringify(S.pages) !== before) {
    buildPages();
    for (const v of views.values()) if (!v.rendered) renderPage(v.pid);
  } else redrawAll();
  S.dirty = true;
  showProps();
  refreshButtons();
}
function undo() { if (S.undo.length) { S.redo.push(snapshot()); restore(S.undo.pop()); } }
function redo() { if (S.redo.length) { S.undo.push(snapshot()); restore(S.redo.pop()); } }

// ------------------------------------------------------------------ zoom
function zoom(f) {
  const ns = Math.max(0.3, Math.min(4, S.scale * f));
  if (Math.abs(ns - S.scale) < 1e-3) return;
  cancelEditing(true);
  S.scale = ns;
  rerenderAll();
  refreshButtons();
}

// ------------------------------------------------------------------ find
let finds = [], findAt = -1, findTimer = null;
async function runFind() {
  const q = $('ed-find').value.trim().toLowerCase();
  finds = []; findAt = -1;
  if (!q) { updateFindHits(); $('ed-find-count').textContent = ''; return; }
  const n = S.pages.length;
  for (let i = 0; i < n; i++) {
    const p = S.pages[i];
    const v = views.get(p.id);
    if (!v) continue;
    if (!v.lines && n > 20) $('ed-find-count').textContent = `${i + 1}/${n}…`;
    const lines = await loadLines(v);
    if ($('ed-find').value.trim().toLowerCase() !== q) return;     // typed on meanwhile
    for (const l of lines) {
      const t = l.text.toLowerCase();
      for (let k = t.indexOf(q); k >= 0; k = t.indexOf(q, k + 1)) finds.push({ pid: p.id, l, start: k, end: k + q.length });
    }
  }
  $('ed-find-count').textContent = finds.length ? `${finds.length} found` : 'Not found';
  updateFindHits();
  if (finds.length) nextFind(1);
}
function findRect(f) {
  const l = f.l, len = Math.max(1, l.text.length), w = l.x1 - l.x0;
  const b = lineBox(l);
  return [l.x0 + w * f.start / len, b[1], l.x0 + w * f.end / len, b[3]];
}
function updateFindHits(onlyPid) {
  for (const v of views.values()) {
    if (onlyPid && v.pid !== onlyPid) continue;
    v.finds.replaceChildren();
    if (!v.vp) continue;
    finds.forEach((f, k) => {
      if (f.pid !== v.pid) return;
      const r = normRect(v.vp.convertToViewportRectangle(findRect(f)));
      const d = document.createElement('div');
      d.className = 'ed-find-hit' + (k === findAt ? ' current' : '');
      Object.assign(d.style, { left: r.x + 'px', top: r.y + 'px', width: r.w + 'px', height: r.h + 'px' });
      v.finds.appendChild(d);
    });
  }
}
function nextFind(step) {
  if (!finds.length) return;
  findAt = (findAt + step + finds.length) % finds.length;
  updateFindHits();
  const f = finds[findAt], v = views.get(f.pid);
  $('ed-find-count').textContent = `${findAt + 1} of ${finds.length}`;
  const r = normRect(v.vp.convertToViewportRectangle(findRect(f)));
  const top = v.el.getBoundingClientRect().top + window.scrollY + r.y - window.innerHeight / 3;
  window.scrollTo({ top, behavior: 'smooth' });
}

// ------------------------------------------------------------------ signature
function setupSignPad() {
  const dlg = $('ed-sign-dlg'), pad = $('ed-sign-pad'), ctx = pad.getContext('2d');
  let drawing = false, any = false, last = null;
  const clear = () => { ctx.clearRect(0, 0, pad.width, pad.height); any = false; $('ed-sign-ok').disabled = true; };
  const pos = (e) => { const r = pad.getBoundingClientRect(); return { x: (e.clientX - r.left) * pad.width / r.width, y: (e.clientY - r.top) * pad.height / r.height }; };
  pad.addEventListener('pointerdown', (e) => { drawing = true; last = pos(e); pad.setPointerCapture(e.pointerId); e.preventDefault(); });
  pad.addEventListener('pointermove', (e) => {
    if (!drawing) return;
    const p = pos(e);
    ctx.strokeStyle = '#0b1f4a'; ctx.lineWidth = 3; ctx.lineCap = 'round'; ctx.lineJoin = 'round';
    ctx.beginPath(); ctx.moveTo(last.x, last.y); ctx.lineTo(p.x, p.y); ctx.stroke();
    last = p; any = true; $('ed-sign-ok').disabled = false;
  });
  const stop = () => { drawing = false; };
  pad.addEventListener('pointerup', stop); pad.addEventListener('pointercancel', stop);
  $('ed-sign-clear').addEventListener('click', clear);
  $('ed-sign').addEventListener('click', () => { clear(); dlg.showModal(); });
  dlg.addEventListener('close', () => {
    if (dlg.returnValue !== 'ok' || !any) return;
    const crop = cropCanvas(pad);
    if (!crop) return;
    const id = newId('i');
    S.images[id] = crop;
    S.pendingImage = id;
    setTool('place');
    S.pendingImage = id;
  });
}
function cropCanvas(c) {
  const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  let x0 = c.width, y0 = c.height, x1 = -1, y1 = -1;
  for (let y = 0; y < c.height; y++) for (let x = 0; x < c.width; x++) {
    if (d[(y * c.width + x) * 4 + 3] > 10) { if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
  }
  if (x1 < 0) return null;
  const pad = 4;
  x0 = Math.max(0, x0 - pad); y0 = Math.max(0, y0 - pad); x1 = Math.min(c.width - 1, x1 + pad); y1 = Math.min(c.height - 1, y1 + pad);
  const out = document.createElement('canvas');
  out.width = x1 - x0 + 1; out.height = y1 - y0 + 1;
  out.getContext('2d').drawImage(c, x0, y0, out.width, out.height, 0, 0, out.width, out.height);
  return { dataUrl: out.toDataURL('image/png'), w: out.width, h: out.height };
}

// ------------------------------------------------------------------ download
async function buildPdf() {
  const { PDFDocument, StandardFonts, rgb, degrees, BlendMode } = PDFLib;
  const libs = [];
  for (const s of S.sources) libs.push(await PDFDocument.load(s.bytes, { updateMetadata: false }));
  const out = libs[0];
  const own = out.getPages();
  const foreign = new Map();
  for (let si = 1; si < libs.length; si++) {
    const idxs = [...new Set(S.pages.filter((p) => p.src === si).map((p) => p.idx))];
    if (!idxs.length) continue;
    const copied = await out.copyPages(libs[si], idxs);
    idxs.forEach((ix, k) => foreign.set(si + ':' + ix, copied[k]));
  }
  for (let i = out.getPageCount() - 1; i >= 0; i--) out.removePage(i);
  const fonts = {};
  const font = async (o) => {
    const key = o.font + (o.bold ? 'B' : '');
    const std = { sans: StandardFonts.Helvetica, sansB: StandardFonts.HelveticaBold, serif: StandardFonts.TimesRoman,
                  serifB: StandardFonts.TimesRomanBold, mono: StandardFonts.Courier, monoB: StandardFonts.CourierBold }[key];
    return fonts[key] || (fonts[key] = await out.embedFont(std));
  };
  const imgs = {};
  const color = (hex) => rgb(...hexToRgb01(hex));
  for (const p of S.pages) {
    const pg = p.src === 0 ? own[p.idx] : foreign.get(p.src + ':' + p.idx);
    out.addPage(pg);
    if (p.rot) pg.setRotation(degrees(((pg.getRotation().angle + p.rot) % 360 + 360) % 360));
    for (const o of S.objs[p.id] || []) {
      if (o.type === 'edit') {
        const c = normRect(o.cover);
        pg.drawRectangle({ x: c.x, y: c.y, width: c.w, height: c.h, color: color(o.bg) });
        if (o.text) pg.drawText(o.text, { x: o.x, y: o.y, size: o.size, font: await font(o), color: color(o.color) });
      } else if (o.type === 'text') {
        pg.drawText(o.text, { x: o.x, y: o.y, size: o.size, font: await font(o), color: color(o.color), rotate: degrees(o.rot) });
      } else if (o.type === 'highlight') {
        pg.drawRectangle({ x: o.x, y: o.y, width: o.w, height: o.h, color: rgb(1, 0.84, 0), opacity: 0.4,
                           blendMode: BlendMode.Multiply, rotate: degrees(o.rot) });
      } else if (o.type === 'whiteout') {
        pg.drawRectangle({ x: o.x, y: o.y, width: o.w, height: o.h, color: rgb(1, 1, 1), rotate: degrees(o.rot) });
      } else if (o.type === 'img') {
        const im = imgs[o.img] || (imgs[o.img] = await out.embedPng(S.images[o.img].dataUrl));
        pg.drawImage(im, { x: o.x, y: o.y, width: o.w, height: o.h, rotate: degrees(o.rot) });
      }
    }
  }
  return out.save({ useObjectStreams: true });
}

async function download() {
  if (!S.sources.length) return;
  cancelEditing(true);
  if (editing) return;
  const btn = $('ed-download');
  btn.disabled = true;
  status('Making your PDF…');
  try {
    const bytes = await buildPdf();
    // Read it back before handing it over, so a broken file is never saved.
    const check = await pdfjsLib.getDocument({ ...PDFJS_OPTS, data: bytes.slice() }).promise;
    const ok = check.numPages === S.pages.length;
    check.destroy();
    if (!ok) throw new Error('page count');
    const url = URL.createObjectURL(new Blob([bytes], { type: 'application/pdf' }));
    const a = document.createElement('a');
    a.href = url; a.download = S.name + '-edited.pdf';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    S.dirty = false;
    status(`Downloaded ${S.name}-edited.pdf. Your original file was not changed.`);
  } catch (e) {
    console.error(e);
    status('The edited PDF could not be made. Nothing was downloaded. Try again, or use the Windows app for this file.', true);
  } finally {
    refreshButtons();
  }
}

// ------------------------------------------------------------------ wiring
function refreshButtons() {
  const has = S.sources.length > 0;
  for (const id of ['ed-download', 'ed-sign', 'ed-zoom-in', 'ed-zoom-out', 'ed-find', 'ed-merge']) $(id).disabled = !has;
  $('ed-merge').closest('label').classList.toggle('disabled', !has);
  for (const b of document.querySelectorAll('#ed-tools .tool')) b.disabled = !has;
  $('ed-undo').disabled = !S.undo.length;
  $('ed-redo').disabled = !S.redo.length;
  $('ed-zoom').textContent = Math.round(S.scale * 100) + '%';
}

function typingTarget(t) {
  return t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
}

function init() {
  const pick = (e) => { const f = e.target.files[0]; e.target.value = ''; openFile(f); };
  $('ed-open').addEventListener('change', pick);
  $('ed-open2').addEventListener('change', pick);
  $('ed-merge').addEventListener('change', (e) => { const f = e.target.files[0]; e.target.value = ''; mergeFile(f); });
  $('ed-download').addEventListener('click', download);
  $('ed-undo').addEventListener('click', undo);
  $('ed-redo').addEventListener('click', redo);
  $('ed-zoom-in').addEventListener('click', () => zoom(1.2));
  $('ed-zoom-out').addEventListener('click', () => zoom(1 / 1.2));
  $('ed-delete').addEventListener('click', deleteSelected);
  for (const b of document.querySelectorAll('#ed-tools .tool')) b.addEventListener('click', () => setTool(b.dataset.tool));
  for (const id of ['ed-font', 'ed-bold', 'ed-size', 'ed-color']) $(id).addEventListener('change', propChanged);
  $('ed-find').addEventListener('input', () => { clearTimeout(findTimer); findTimer = setTimeout(runFind, 250); });
  $('ed-find').addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); nextFind(e.shiftKey ? -1 : 1); } });
  setupSignPad();

  const work = $('ed-work');
  work.addEventListener('dragover', (e) => { e.preventDefault(); work.classList.add('dragging'); });
  work.addEventListener('dragleave', (e) => { if (e.target === work) work.classList.remove('dragging'); });
  work.addEventListener('drop', (e) => {
    e.preventDefault(); work.classList.remove('dragging');
    const f = e.dataTransfer.files[0];
    if (!f) return;
    if (S.sources.length && confirm(`Add the pages of ${f.name} at the end?\n\nChoose Cancel to open it instead.`)) mergeFile(f);
    else openFile(f);
  });

  document.addEventListener('keydown', (e) => {
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.key.toLowerCase() === 'o') { e.preventDefault(); $('ed-open').click(); return; }
    if (!S.sources.length) return;
    if (mod && e.key.toLowerCase() === 's') { e.preventDefault(); download(); return; }
    if (typingTarget(e.target)) return;
    if (mod && e.key.toLowerCase() === 'z' && !e.shiftKey) { e.preventDefault(); undo(); }
    else if (mod && (e.key.toLowerCase() === 'y' || (e.key.toLowerCase() === 'z' && e.shiftKey))) { e.preventDefault(); redo(); }
    else if (mod) return;
    else if (e.key === 'Delete' || e.key === 'Backspace') { if (S.sel) { e.preventDefault(); deleteSelected(); } }
    else if (e.key === 'Escape') { if (S.tool === 'place') setTool('select'); else select(null, null); }
    else {
      const t = { v: 'select', e: 'edit', t: 'text', h: 'highlight', w: 'whiteout' }[e.key.toLowerCase()];
      if (t) setTool(t);
    }
  });
  window.addEventListener('beforeunload', (e) => { if (S.dirty) { e.preventDefault(); e.returnValue = ''; } });

  const ready = async () => {
    try { const d = await PDFLib.PDFDocument.create(); encoder = await d.embedFont(PDFLib.StandardFonts.Helvetica); } catch (_) { encoder = null; }
  };
  if (window.PDFLib) ready(); else window.addEventListener('load', ready);
  refreshButtons();
}

init();
// For automated checks in the browser only; it changes nothing.
window.__editor = { S, views, buildPdf };
