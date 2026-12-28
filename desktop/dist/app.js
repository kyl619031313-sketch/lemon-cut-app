// 左侧工程列表、首页、成片和文稿；新建、进度、说一句、导出在 make.js。数据只来自外壳转发的服务接口，没有的字段就不显示，不编。
const { invoke } = window.__TAURI__.core, { listen } = window.__TAURI__.event;
const $ = id => document.getElementById(id), H = document.documentElement;
const mark = stage => invoke('page_ready', { stage });
// 建元素：文字一律走 textContent，工程名和文稿里有什么符号都不会被当成网页代码
function h(sel, props = {}, ...kids) {
  const [tag, ...cls] = sel.split('.'), el = document.createElement(tag);
  if (cls.length) el.className = cls.join(' ');
  for (const [k, v] of Object.entries(props)) {
    if (k in el && typeof v !== 'string') el[k] = v; else if (v != null) el.setAttribute(k, v);
  }
  el.append(...kids.flat().filter(k => k != null && k !== false));
  return el;
}
// 图标。写死在这里的线条，不含任何外来内容
const ICONS = {
  ok: '<path d="m5 12.500 4.500 4.500L19 7.500"/>', plus: '<path d="M12 5.500v13M5.500 12h13"/>', go: '<path d="M5 12h13.500M13 6.500l5.500 5.500-5.500 5.500"/>',
  play: '<path d="M8 5.500v13l10.500-6.500z" fill="currentColor"/>', pause: '<path d="M8.500 6v12M15.500 6v12" stroke-width="3"/>',
  vol: '<path d="M4 10v4h3.500L12 18V6L7.500 10zM15.500 9.500a3.500 3.500 0 0 1 0 5M18 7a7 7 0 0 1 0 10"/>', mute: '<path d="M4 10v4h3.500L12 18V6L7.500 10zM16 10l4.500 4.500M20.500 10 16 14.500"/>',
  down: '<path d="M12 4.500V15M7.500 11l4.500 4.500 4.500-4.500M5 19.500h14"/>', send: '<path d="M12 19V5.500M6.500 11 12 5.500l5.500 5.500"/>', box: '<path d="M4 5h16v4.500H4zM5.500 9.500V19h13V9.500M10 13h4"/>', undo: '<path d="M8.500 5 4.500 9l4 4M5 9h9a5 5 0 0 1 0 10h-3"/>',
};
function icon(name, cls = '') {
  const t = document.createElement('template');
  t.innerHTML = `<svg class="i ${cls}" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;
  return t.content.firstChild;
}
/** 带图标的按钮，文字单独一格，改字时不碰图标 */
const ibtn = (name, text, onclick, cls = '', props = {}) => h('button.btn' + cls, { type: 'button', onclick, ...props }, icon(name), h('span', {}, text));
const relabel = (b, t) => { (b.querySelector('span') || b).textContent = t; };
const btn = (text, onclick, cls = '', props = {}) => h('button.btn' + cls, { type: 'button', onclick, ...props }, text);
let testing = false;
// 记在本机的偏好。自动测试时只放内存，不动用户存下的设置
const mem = {}, pref = {
  get: k => testing ? mem[k] || null : localStorage.getItem(k),
  set: (k, v) => { if (testing) mem[k] = v; else if (v) localStorage.setItem(k, v); else localStorage.removeItem(k); },
};

// ---------- 外观：主题、壁纸分档（只作记录，压色已统一）、透明开关 ----------
const sysDark = matchMedia('(prefers-color-scheme: dark)');
let wall = null, testWall = null, sysOpaque = false, noGlass = false, wallAt = 0;
function tierOf(w, theme) {
  if (!w || !w.ok) return 'fallback';
  if (theme === 'light' ? w.luma < 0.35 : w.luma > 0.65) return 'opposite';
  return w.sat > 0.5 ? 'vivid' : 'normal';
}
function paintLook() {
  H.dataset.tier = tierOf(wall, H.dataset.theme);
  const off = sysOpaque || noGlass || !!pref.get('opaque');
  H.toggleAttribute('data-opaque', off);
  const g = $('glass'); g.disabled = sysOpaque || noGlass; g.setAttribute('aria-pressed', !off);
  g.title = sysOpaque ? '系统设置里打开了「降低透明度」或高对比度' : noGlass ? '毛玻璃没有生效，先用实色背景' : off ? '打开透明效果' : '关闭透明效果';
}
function setTheme(t, chosen) {
  H.dataset.theme = t; paintLook();
  // 窗口的原生毛玻璃也要跟着变，不然深色页面后面还是浅色玻璃
  if (chosen) { pref.set('theme', t); nativeTheme(t); }
}
const nativeTheme = t => { const w = window.__TAURI__.window; if (w) w.getCurrentWindow().setTheme(t).catch(() => mark('set theme failed')); };
/** 全屏时系统收起三个窗口按钮，顶上那一细行也跟着收掉；退出全屏再放回来 */
const appWin = window.__TAURI__.window && window.__TAURI__.window.getCurrentWindow();
const paintFull = () => appWin.isFullscreen().then(on => document.documentElement.toggleAttribute('data-full', on === true), () => mark('fullscreen check failed'));
if (appWin && appWin.isFullscreen) { paintFull(); listen('tauri://resize', paintFull); }
/** 首页每块面板后面各垫一块系统毛玻璃，缝隙直接是桌面。位置由页面量好报给外壳，垫好了才标 data-panes。
    开场、全屏、实色和其他页报空的，外壳就换回整窗一块。Windows 做不到逐块垫，永远答 false，这里只顺带告诉它深浅色 */
let panesKey = '';
async function paintPanes() {
  const split = page === 'home' && !['boot', 'opaque', 'full'].some(k => k in H.dataset);
  const boxes = split ? [...document.querySelectorAll('.tb,.pane')].map(e => e.getBoundingClientRect()).filter(r => r.width >= 1 && r.height >= 1).map(r => [r.x, r.y, r.width, r.height]) : [];
  const dark = H.dataset.theme === 'dark', key = JSON.stringify([boxes, innerWidth, dark]);
  if (key === panesKey) return;
  panesKey = key;
  if (!split) H.removeAttribute('data-panes');
  const ok = await invoke('glass_panels', { panels: boxes, width: innerWidth, dark }).catch(() => false);
  if (key !== panesKey) return;
  // 弹窗压暗只压面板，不压缝隙里的桌面
  H.style.setProperty('--panes-clip', `path("${boxes.map(([x, y, w, h]) => `M${x + 14} ${y}h${w - 28}a14 14 0 0 1 14 14v${h - 28}a14 14 0 0 1-14 14h${28 - w}a14 14 0 0 1-14-14v${28 - h}a14 14 0 0 1 14-14z`).join('')}")`);
  H.toggleAttribute('data-panes', split && ok === true);
}
const paneSizes = new ResizeObserver(paintPanes);
new MutationObserver(paintPanes).observe(H, { attributeFilter: ['data-theme', 'data-page', 'data-boot', 'data-opaque', 'data-full'] });
// 网页引擎自己报得出的几项：增强对比度、强制颜色、降低透明度，任一项开着都回实色
const plain = ['(prefers-contrast: more)', '(forced-colors: active)', '(prefers-reduced-transparency: reduce)'].map(q => matchMedia(q));
plain.forEach(q => q.addEventListener('change', () => readLook()));
async function readLook() {
  // 问不到材质也当没有：压色很薄，宁可不透，也不能让字看不清
  [sysOpaque, noGlass] = await Promise.all([invoke('reduce_transparency').catch(() => false), invoke('glass_ready').then(ok => ok !== true, () => true)]);
  sysOpaque = sysOpaque || plain.some(q => q.matches);
  paintLook();
  if (Date.now() - wallAt < 30000) return;
  wallAt = Date.now();
  const w = await invoke('wallpaper_stats').catch(() => null);
  wall = testWall || w;
  paintLook(); mark('wallpaper ' + H.dataset.tier);
}
$('theme').onclick = () => setTheme(H.dataset.theme === 'dark' ? 'light' : 'dark', true);
$('glass').onclick = () => { pref.set('opaque', pref.get('opaque') ? '' : '1'); paintLook(); };
sysDark.addEventListener('change', () => { if (!pref.get('theme')) setTheme(sysDark.matches ? 'dark' : 'light'); });

// ---------- 数据 ----------
let svc = { state: 'starting', msg: '' };
const svcWaiting = () => svc.state === 'starting' || svc.state === 'stopped';
const list = { state: 'loading', items: [], old: [], msg: '', turn: 0, took: 0 };      // old：已归档的，只在「已归档」里出现
const stores = new Map();          // 工程 → 草稿。离开后没存上的留着继续重试，存好了才丢掉
const titleOf = id => ([...list.items, ...list.old].find(p => p.id === id) || {}).title || id;
const failMsg = r => (r.body && r.body.msg) || '服务没有回应';

async function loadProjects(quiet) {
  if (svc.state !== 'ready') { list.state = svcWaiting() ? 'loading' : 'error'; list.msg = svc.msg; return redraw(); }
  if (!quiet) { list.state = 'loading'; redraw(); }
  const turn = ++list.turn, r = await invoke('projects_get');
  if (turn < list.took) return;      // 更新的结果已经用上了，晚到的旧列表不要
  if (quiet && r.status !== 200) return;
  if (r.status === 200 && Array.isArray(r.body.projects)) {
    const t = p => Date.parse(p.updatedAt) || -Infinity;
    const all = [...r.body.projects].sort((a, b) => t(b) === t(a) ? 0 : t(b) - t(a)); list.state = 'ready'; list.took = turn;
    list.items = all.filter(p => p.archived !== true); list.old = all.filter(p => p.archived === true);
    for (const p of all) if (p.status === 'running') busyIds.add(p.id); else if (p.status) busyIds.delete(p.id);
    clearTimeout(list.timer);     // 有在处理的，隔几秒看一眼做完没有
    if (busyIds.size) list.timer = setTimeout(() => loadProjects(true), 4000);
  } else { list.state = 'error'; list.msg = failMsg(r); }
  redraw();
}
async function retryProjects() { await invoke('service_retry'); if (svc.state === 'ready') await loadProjects(); }
/** 列表有变化：左侧换新；首页只在看得见的内容变了才重画，免得每几秒闪一下 */
const redraw = () => {
  paintSide(); paintAt();
  if (page === 'home') paintHome();
  else if (page === 'doc' && $('dtitle')) $('dtitle').textContent = titleOf(doc.id);
};

function when(iso) {
  const d = new Date(iso || NaN); if (isNaN(d)) return '时间未知';
  const day = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()), now = new Date();
  const ago = Math.round((day(now) - day(d)) / 864e5), hm = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  if (ago === 0) return '今天 ' + hm; if (ago === 1) return '昨天 ' + hm;
  return (d.getFullYear() === now.getFullYear() ? '' : d.getFullYear() + '年') + `${d.getMonth() + 1}月${d.getDate()}日` + (d.getFullYear() === now.getFullYear() ? ' ' + hm : '');
}
function clock(ms) {
  const s = Math.floor(ms / 1000), p = n => String(n).padStart(2, '0');
  return s >= 3600 ? `${Math.floor(s / 3600)}:${p(Math.floor(s / 60) % 60)}:${p(s % 60)}` : `${Math.floor(s / 60)}:${p(s % 60)}`;
}

// ---------- 页面 ----------
let page = 'home', doc = null, query = '', drawn = '';
function go(to) {
  LemonBoot.end();
  if (page === 'doc') leaveDoc();
  page = to; side(false); draw(); focusTitle();
}
const focusTitle = () => { const t = $('m').querySelector('h1'); if (t) t.focus({ preventScroll: true }); };
document.querySelectorAll('.tb [data-p]').forEach(b => b.onclick = () => go(b.dataset.p));
$('new').onclick = () => go('new');
document.querySelector('.srch').oninput = e => { query = e.target.value; paintSide(); };
/** 工程列表平时在左栏；首页点「全部」、窗口很窄时点顶栏「工程」，它就浮出来 */
const openers = () => [$('all'), $('menu')].filter(Boolean);
function side(on) {
  const was = $('ui').hasAttribute('data-side'); $('ui').toggleAttribute('data-side', on);
  openers().forEach(b => b.setAttribute('aria-expanded', String(on)));
  if (!on) { shelf.on = false; shelfSay(''); }
  if (on && !was) { paintSide(); document.querySelector('.srch').focus({ preventScroll: true }); }
}
const sideBack = () => { side(false); const b = openers().find(x => x.checkVisibility()); if (b) b.focus({ preventScroll: true }); };
addEventListener('pointerdown', e => { if ($('ui').hasAttribute('data-side') && !e.target.closest('#side,#menu,#all')) side(false); });
$('menu').onclick = () => side(!$('ui').hasAttribute('data-side'));
addEventListener('keydown', e => { if (e.key === 'Escape' && $('ui').hasAttribute('data-side')) sideBack(); });

const skeleton = () => [70, 52, 62].map(w => h('div.sk', { style: `width:${w}%` }));
const blank = (title, sub, action) => h('div.blank', {}, h('h2', {}, title), h('p.sub', {}, sub), action);
/** 一条工程现在怎么样。服务没给的不猜：有成片时长才说「可以导出」 */
function stateOf(p) {
  if (p.status === 'running') return h('span.state.r', {}, '正在处理');
  if (p.status === 'failed') return h('span.state.x', {}, '没做完');
  if (p.unsureCount > 0) return h('span.state.q', {}, `${p.unsureCount} 处拿不准`);
  return p.durationMs > 0 ? h('span.state', {}, '可以导出') : null;
}
const item = p => h('div.itr' + (canShelve(p) ? '.can' : ''), {}, h('button.it', { type: 'button', title: p.title, 'aria-current': doc && doc.id === p.id ? 'true' : null, onclick: () => { side(false); openDoc(p.id); } }, swatch(p),
  h('span', {}, h('b', {}, p.title), h('span.sub', {}, when(p.updatedAt)), stateOf(p)), h('time', {}, p.status !== 'running' && p.durationMs > 0 ? clock(p.durationMs) : '')), shelveBtn(p));
function paintSide() {
  paintShelf();
  const box = $('its'), q = query.trim().toLowerCase(), from = shelf.on ? list.old : list.items, hit = from.filter(p => p.title.toLowerCase().includes(q));
  const key = JSON.stringify([list.state, list.msg, q, shelf.on, list.old.length, hit, hit.map(canShelve), doc && doc.id, new Date().toDateString()]);
  if (box.dataset.key === key) return;
  const at = box.scrollTop, had = box.contains(document.activeElement) && document.activeElement.title; box.dataset.key = key;
  box.replaceChildren(...(list.state === 'loading' ? skeleton()
    : list.state === 'error' ? [blank('工程列表读不出来', '你的工程文件没有被改动。' + (list.msg || ''), btn('重试', retryProjects))]
    : !from.length ? [list.old.length ? blank('最近没有工程', '归档的在下面「已归档」里') : blank('还没有工程', '剪好的会列在这里')]
    : hit.length ? hit.map(shelf.on ? oldItem : item) : [h('div.blank', { role: 'status' }, h('h2', {}, '没有找到这个工程'))]));
  box.scrollTop = at;
  if (had) { const b = [...box.querySelectorAll('button')].find(x => x.title === had); if (b) b.focus({ preventScroll: true }); }
}
const paintAt = () => { $('at').textContent = page === 'new' ? '新建剪辑' : page === 'doc' ? titleOf(doc.id) : ''; };
function draw() {
  H.dataset.page = page;
  document.querySelectorAll('.tb [data-p]').forEach(b => b.dataset.p === page ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current'));
  $('m').replaceChildren(page === 'home' ? home() : page === 'new' ? newPage() : docPage());
  paneSizes.disconnect(); document.querySelectorAll('.tb,.pane').forEach(e => paneSizes.observe(e));
  paintSide(); paintAt(); paintLeft(); updPage();
}
// 上次打开的 → 没有记录就取最近更新的 → 都没有就不显示
const lastOne = () => list.state !== 'ready' || !list.items.length ? null : list.items.find(p => p.id === pref.get('last')) || (Date.parse(list.items[0].updatedAt) ? list.items[0] : null);
/** 首页底部那一排：上次那条在最前，后面按更新时间，最多四条 */
const recent = () => { const last = lastOne(); return (last ? [last, ...list.items.filter(p => p !== last)] : list.items).slice(0, 4); };
const homeKey = () => JSON.stringify([list.state, list.msg, list.items.length, list.old.length, recent(), lastOne(), new Date().toDateString()]);
/** 界面里不放视频画面，工程用色块认：同一条在首页和「全部工程」里颜色一样 */
const swatch = p => h('span.sw', { 'aria-hidden': 'true', style: `--h:${list.items.indexOf(p) * 55 % 360}deg` });
function card(p) {
  const last = p === lastOne(), day = Date.parse(p.updatedAt) ? when(p.updatedAt).replace(/ [\d:]+$/, '') : '';
  return h('button.pj', { type: 'button', title: (last ? '继续改 ' : '') + p.title, onclick: () => openDoc(p.id) },
    h('span.pt', {}, swatch(p), last && h('span.tag', {}, '继续上次', icon('go'))),
    h('span.pb', {}, h('b.cut', {}, p.title), h('span.meta', {}, day && h('span', {}, day), stateOf(p), p.status !== 'running' && p.durationMs > 0 ? h('time', {}, clock(p.durationMs)) : null)));
}
/** 声波底下写的是上次那条的真实时长；服务没给就不写 */
function lengths() {
  const p = lastOne(); if (!p || p.status === 'running' || !(p.durationMs > 0)) return [];
  return [h('div.len', { title: p.title }, h('span.cut', {}, p.sourceDurationMs > 0 ? '原片 ' + clock(p.sourceDurationMs) : p.title), h('span', {}, '成片 ' + clock(p.durationMs)))];
}
function strip() {
  const n = list.items.length, old = list.old.length, ghost = () => h('div.pj.wait', {}, h('span.pt', {}, h('span.sw')), h('span.pb', {}, h('span.gh'), h('span.gh')));
  const say = (title, sub, action) => h('div.pj.say', {}, h('div', {}, h('b', {}, title), h('p.sub', {}, sub)), action);
  return [h('header', {}, h('h2', {}, '最近工程'), list.state === 'ready' && n + old > 0 && h('button.nav', { type: 'button', id: 'all', 'aria-expanded': 'false', 'aria-controls': 'side', onclick: () => { shelf.on = !n; side(true); } }, n ? `全部 ${n} 个` : `已归档 ${old} 个`, icon('go'))),
    h('div.pjs', { 'aria-busy': String(list.state === 'loading') }, list.state === 'loading' ? [1, 2, 3, 4].map(ghost)
      : list.state === 'error' ? say('工程列表读不出来', '你的工程文件没有被改动。' + (list.msg || ''), btn('重试', retryProjects))
      : n ? recent().map(card) : [h('div.pj.none', {}, h('span.pt', {}, h('span.sw')), h('span.pb', {}, h('b', {}, old ? '最近没有工程' : '还没有工程'), h('span.meta', {}, old ? '归档的可以找回' : '剪好的会列在这里'))), ...[1, 2, 3].map(() => h('div.pj.none'))])];
}
// 声波是示意图，灰的几段是剪掉的地方
const bars = () => Array.from({ length: 80 }, (_, i) => h('i' + ((i > 17.6 && i < 26.4) || (i > 49.6 && i < 56) ? '.x' : ''), { style: `height:${(10 + Math.abs(Math.sin(i * .7) * Math.cos(i * .23)) * 70).toFixed(1)}px;--i:${i}` }));
function home() {
  drawn = homeKey();
  return h('section.home', {},
    h('div.pane.hero', {}, h('div', {}, h('h1', { tabIndex: -1 }, '口误、重说', h('br'), h('em', {}, '自动剪掉')), h('p', {}, '拖一条竖屏口播视频进来，就能开始'),
      h('button.btn.pri.big', { type: 'button', id: 'start-new', onclick: () => go('new') }, '新建剪辑', icon('go'))),
    h('div.wv', {}, h('div.bars', { 'aria-hidden': 'true' }, bars()), h('div', { id: 'lens' }, lengths()))),
    h('section.pane.strip', { 'aria-label': '最近工程' }, h('div', { id: 'left2' }), h('div', { id: 'recent' }, strip())));
}
/** 列表变了只换底部那排和时长，标题和声波不动 */
function paintHome() {
  if (homeKey() === drawn) return;
  drawn = homeKey();
  const box = $('recent'), a = document.activeElement, had = box.contains(a) && (a.id || a.title);
  box.replaceChildren(...strip().filter(Boolean)); $('lens').replaceChildren(...lengths());
  if (had) { const b = [...box.querySelectorAll('button')].find(x => (x.id || x.title) === had); if (b) b.focus({ preventScroll: true }); }
}
/** 离开文稿后还有没存上的，在左侧提醒，点了能回去。首页没有左栏，自己放一份 */
function paintLeft() {
  const lost = [...stores].filter(([, s]) => s.unsaved && !s.leaving && !(doc && doc.store === s));
  const make = () => lost.map(([id]) => h('div.note', { role: 'alert' }, h('p', {}, h('b', {}, `《${titleOf(id)}》有修改没存上`)), btn('回去处理', () => { side(false); openDoc(id); })));
  $('left').replaceChildren(...make()); $('menu').toggleAttribute('data-dot', lost.length > 0);
  if ($('left2')) $('left2').replaceChildren(...make());
}

// ---------- 文稿改字 ----------
const transport = {
  get: project => invoke('draft_get', { project }),
  put: (project, baseRev, draft) => invoke('draft_put', { project, baseRev, draft }),
};
function openDoc(id) {
  if (page === 'doc') leaveDoc();
  pref.set('last', id);
  let store = stores.get(id);
  if (!store) stores.set(id, store = new LemonDraft.DraftStore(id, transport, s => { if (doc && doc.store === s) paintDoc(); else paintLeft(); }));
  store.leaving = false;
  doc = { id, store, state: 'loading', msg: '', segs: [], open: null, rows: new Map(), before: new Map(), job: { state: 'idle', progress: 0 }, film: { ready: false } };
  page = 'doc'; draw(); focusTitle(); if (svc.state === 'ready') loadTemplates();
  return loadDoc();
}
async function loadDoc() {
  const d = doc;
  if (svc.state !== 'ready') { if (!svcWaiting()) { d.state = 'error'; d.msg = svc.msg; d.store.ready || d.store.set('locked', svc.msg); draw(); } return; }
  d.state = 'loading'; draw();
  const [job, film] = await Promise.all([ask('job_get', { project: d.id }), ask('preview_get', { project: d.id })]);
  if (doc !== d) return;
  if (good(job)) setJob(d, job.body);
  takeFilm(d, film);
  // 第一次还没做完：只看进度，这时还没有文稿
  if (!d.film.ready && !d.film.bad && (d.job.state === 'running' || d.job.state === 'failed')) { d.state = 'work'; draw(); if (d.job.state === 'running') poll(d); return; }
  if (d.job.state === 'running') { d.reread = true; d.last = { kind: 'words', state: 'doing', text: '' }; poll(d); }
  else if (d.job.state === 'failed') d.last = { kind: 'words', state: 'failed', text: '' };
  d.store.resume();     // 草稿和原文同时读；草稿没回来之前句子能看、不能改
  const r = await invoke('segments_get', { project: d.id });
  if (doc !== d) return;
  if (r.status === 200 && Array.isArray(r.body.segments)) { d.segs = [...r.body.segments].sort((a, b) => a.order - b.order); d.state = 'ready'; }
  else { d.state = 'error'; d.msg = failMsg(r); }
  draw();
}
function leaveDoc() {
  const { store, id } = doc; stopAudio(); clearTimeout(doc.timer); if (doc.video) doc.video.pause(); doc = null;
  if (busyIds.size) loadProjects(true);
  store.leaving = true;           // 正在存的这一小会儿先不提醒
  store.flush().then(ok => {
    if (doc && doc.store === store) return;
    store.leaving = false;
    if (ok) { store.close(); stores.delete(id); }
    paintLeft();
  });
}
function docPage() {
  if (doc.state === 'work') return workPage();
  const d = doc, bad = d.state === 'error'; let nth = 0;     // 第几句只数没剪掉的
  stopAudio(); d.video = null; d.now = null; d.rows.clear(); d.open = null;
  const body = d.state === 'loading' ? skeleton()
    : bad ? blank('文稿读不出来', '你的工程文件没有被改动。' + d.msg, btn('重试', async () => { await invoke('service_retry'); if (doc === d && svc.state === 'ready') loadDoc(); }))
    : d.segs.length ? d.segs.map(s => segRow(d, s, s.cut ? 0 : ++nth)) : blank('这个工程还没有文稿', '');
  const out = h('div.film', {}, h('section.glass.txt' + (d.showCut ? '.showcut' : ''), {},
    h('div.dh', {}, h('div.line', {}, h('div', {}, h('h1', { id: 'dtitle', tabIndex: -1 }, titleOf(d.id)), h('span.sub', { id: 'unsure' })), cutBtn(d), h('span.sub', { id: 'saved', role: 'status' })), h('div', { id: 'note' })),
    h('div.scr', { id: 'scr' }, body), h('div', { id: 'exnote' }), d.state === 'ready' && d.film.ready ? sayBar(d) : null),
  h('section.glass.reel', { 'aria-label': '成片' }, h('div.vwrap', {}, filmPane(d)), h('div.aside', {}, h('div.under', {}, h('span.sub', { id: 'tname' }),
    ibtn('undo', '撤销上一次修改', () => undoLast(d), '', { id: 'undo', title: '撤销上一次修改', hidden: true })), ibtn('down', '导出', () => exportFilm(d), '.pri', { id: 'export', disabled: true }))));
  queueMicrotask(() => { if (doc === d) paintDoc(); });
  return out;
}
/** 剪掉的句子默认收起，要看再点 */
function cutBtn(d) {
  const n = d.state === 'ready' ? d.segs.filter(s => s.cut).length : 0;
  return n ? h('button.chip', { type: 'button', 'aria-pressed': String(!!d.showCut), onclick: e => { d.showCut = !d.showCut; e.currentTarget.setAttribute('aria-pressed', String(d.showCut)); document.querySelector('.txt').classList.toggle('showcut', d.showCut); } }, `剪掉的 ${n} 句`) : null;
}
function segRow(d, seg, nth) {
  const at = d.film.ready && seg.outStartMs !== undefined ? seg.outStartMs : seg.startMs;     // 有成片就显示成片里的时间
  const time = h('time', { title: nth ? `第 ${nth} 句` : '' }, at == null ? '' : clock(at)), tag = h('small');
  const text = h('span', {}, seg.text == null ? '没有原文' : seg.text);
  if (seg.text == null) return h('div.row.off', {}, h('div.top', {}, time, text, tag));
  if (seg.cut) { tag.textContent = '剪掉'; return h('div.row.off.cutrow', {}, h('div.top', {}, time, text, tag)); }
  const top = h('button.top', { type: 'button', 'aria-expanded': 'false', onclick: () => toggleSeg(d, seg) }, time, text, tag), el = h('div.row', {}, top);
  const r = { el, top, tag, text, time, nth, seg, ed: null }, rv = seg.review;
  if (rv && rv.text) {     // 拿不准的，不用点开就能定
    const hint = h('span.sub', { role: 'status' }), id = seg.segmentId;
    r.quick = [rv.suggest && seg.text.includes(rv.text) ? btn(`改成「${rv.suggest}」`, () => { d.store.replace(id, seg.text.replace(rv.text, rv.suggest)); d.store.flush(); top.focus({ preventScroll: true }); }, '.fix') : null,
      btn('保留原文', () => { d.store.keep(id); d.store.flush(); top.focus({ preventScroll: true }); })].filter(Boolean);
    if (rv.why) el.append(h('p.sub.why', {}, rv.why));     // 为什么拿不准，点开改字时也留着
    el.append(h('div.acts.quick', {}, r.quick, seg.audio ? ibtn('play', '听这句', e => hearSeg(d, seg, e.currentTarget, hint)) : null, hint));
  }
  d.rows.set(seg.segmentId, r);
  return el;
}
const lf = s => s.replace(/\r\n?/g, '\n');
function toggleSeg(d, seg) {
  const was = d.open; stopAudio();
  if (was) { const r = d.rows.get(was); d.open = null; d.store.flush(); r.ed.remove(); r.ed = null; r.el.classList.remove('act'); r.top.setAttribute('aria-expanded', 'false'); }
  if (was === seg.segmentId) return paintDoc();
  jumpTo(d, seg); d.wide = false;
  const id = d.open = seg.segmentId, r = d.rows.get(id), store = d.store;
  const ta = r.ta = h('textarea', { id: 'e', spellcheck: false, 'aria-label': '改这句' });
  const commit = () => {
    if (lf(ta.value) === lf(seg.text)) { if (store.get(id)) store.clear(id); }    // 和原文一样 = 没有修改
    else { const e = store.get(id); if (!e || e.action !== 'replace' || e.text !== ta.value) store.replace(id, ta.value); }
  };
  const grow = () => { if (ta.scrollHeight > ta.clientHeight) ta.style.height = ta.scrollHeight + 2 + 'px'; };
  ta.addEventListener('compositionstart', () => { r.composing = true; });
  ta.addEventListener('input', e => { if (!e.isComposing) commit(); grow(); });    // 拼音没选完不算输入，避免存进半截拼音
  ta.addEventListener('compositionend', () => { r.composing = false; commit(); });
  ta.addEventListener('blur', () => store.flush());                                // 离开这一句就立刻存，不等 1 秒
  const hear = r.hint = h('span.sub', { role: 'status' }, seg.audio ? '' : '没有原声');
  r.keep = btn('保留原文', () => {
    const e = store.get(id);
    if (e && e.action === 'keep') { const b = d.before.get(id); b ? store.replace(id, b) : store.clear(id); }   // 取消时把先前写的字还回来
    else { d.before.set(id, e && e.action === 'replace' && e.text.trim() ? e.text : null); store.keep(id); }
  });
  r.warn = h('p.sub', { hidden: true, role: 'status', style: 'margin-bottom:8px' }, '这句清空了。写上字，或选「保留原文」，才会保存');
  r.ed = h('div.ed', {}, ta, r.orig = h('p.sub', { hidden: true }), seg.review && seg.review.suggest ? h('div.acts.rv', {}, h('span', {}, `「${seg.review.text}」拿不准`), r.sug = btn(`改成「${seg.review.suggest}」`, () => { ta.value = ta.value.replace(seg.review.text, seg.review.suggest); commit(); grow(); ta.focus(); }, '.fix')) : null, r.warn, h('div.acts', {}, ibtn('play', '听这句', e => hearSeg(d, seg, e.currentTarget, hear), '', { disabled: !seg.audio }), r.keep, hear));
  r.el.append(r.ed); r.el.classList.add('act'); r.top.setAttribute('aria-expanded', 'true');
  paintDoc(); grow(); r.el.scrollIntoView({ block: 'nearest' });
  if (!ta.disabled) ta.focus({ preventScroll: true });
}
function noteFor(s) {
  // 自动重试的那一下不收起提示条，免得一闪一闪
  if (s.state === 'error' || (s.state === 'saving' && s.retries > 0)) return ['error', '没存上，你的修改还在页面上', s.msg, [btn('重试', async () => { await invoke('service_retry'); s.resume(); })]];
  if (s.state === 'conflict') return ['conflict', '这份草稿在别处改过，请选留哪一份', '你的修改还在页面上', [btn('用我改的', () => s.resolve('mine')), btn('用别处的', () => s.resolve('theirs'))]];
  if (s.state === 'locked') return ['locked', '草稿读不出来，先锁住编辑，免得盖掉旧草稿', s.msg, [btn('重试', async () => { await invoke('service_retry'); if (svc.state === 'ready') s.resume(); })]];
  return null;
}
function paintDoc() {
  const s = doc.store, box = $('note'); if (!box) return;
  paintFilm(doc);
  $('saved').textContent = { loading: '正在读取草稿…', saving: '正在保存…', dirty: '还没保存', saved: s.savedAt ? '已保存' : '' }[s.state] || '';
  const n = noteFor(s), key = n ? n[0] + n[2] : '';
  if (box.dataset.key !== key) {
    box.dataset.key = key;
    box.replaceChildren(...(n ? [h('div.note', { role: 'alert' }, h('p', {}, h('b', {}, n[1]), n[2] ? h('span.sub', { style: 'display:block' }, n[2]) : null), n[3])] : []));
  }
  let unsure = 0;
  for (const [id, r] of doc.rows) {
    const e = s.get(id), empty = e && e.action === 'replace' && !e.text.trim();
    const t = !e ? '' : e.action === 'keep' ? '保留原文' : empty ? '没写字' : '已改';
    const cur = e && e.action === 'replace' && !empty ? e.text : r.seg.text;
    const at = doc.film.ready && r.seg.outStartMs !== undefined ? r.seg.outStartMs : r.seg.startMs; r.time.textContent = at == null ? '' : clock(at);
    const doubt = !e && !!(r.seg.review && r.seg.review.text); if (doubt) unsure++;
    const word = doubt && cur.includes(r.seg.review.text) ? r.seg.review.text : '';
    if (r.shown !== word + '|' + cur) {      // 看到的就是改过的字；拿不准的词下面画波浪线
      const i = cur.indexOf(word); r.shown = word + '|' + cur;
      r.text.replaceChildren(...(word ? [cur.slice(0, i), h('mark', {}, word), cur.slice(i + word.length)] : [cur]));
    }
    r.el.classList.toggle('doubt', doubt); if (r.quick) for (const b of r.quick) b.disabled = !s.ready;
    if (r.tag.textContent !== (t || (doubt ? '拿不准' : ''))) r.tag.textContent = t || (doubt ? '拿不准' : '');
    if (!r.ed) continue;
    const v = e && e.action === 'replace' ? e.text : r.seg.text;
    if (!r.composing && lf(r.ta.value) !== lf(v)) r.ta.value = v;
    r.ta.disabled = r.keep.disabled = !s.ready; r.warn.hidden = !empty; if (r.sug) r.sug.disabled = !s.ready || !v.includes(r.seg.review.text);
    r.keep.setAttribute('aria-pressed', !!e && e.action === 'keep');
    r.orig.hidden = !e || e.action === 'keep'; r.orig.textContent = '原来是：' + r.seg.text;
  }
  const long = doc.film.ready && doc.film.durationMs > 0 ? '成片 ' + clock(doc.film.durationMs) : '', ready = doc.state === 'ready';
  $('unsure').replaceChildren(...(!ready ? [] : [long, unsure ? h('span', {}, long && '，', h('b', {}, `${unsure} 处拿不准`), doc.film.ready ? h('span.wide', {}, '，不看也能导出') : '') : ''].filter(Boolean)));
  // 刚处理掉的，左侧列表的数字马上跟上，不等下次读列表
  const p = list.items.find(x => x.id === doc.id);
  if (p && ready && s.ready && doc.segs.some(x => x.review) && p.unsureCount != null && p.unsureCount !== unsure) { p.unsureCount = unsure; paintSide(); }
}

// ---------- 听这句 ----------
let audio = null, playing = null;
function stopAudio() {
  const p = playing; if (!p) return; playing = null;
  relabel(p.b, '听这句'); if (p.src) try { p.src.stop(); } catch { /* 已经放完 */ }
}
async function hearSeg(d, seg, b, hint) {
  if (playing) return stopAudio();
  if (d.video) d.video.pause();
  const me = playing = { b }; relabel(b, '停止'); hint.textContent = '';
  try {
    audio = audio || new AudioContext(); audio.resume();     // 要在点击的当下打开，等取完音频系统就不让响了
    const raw = await invoke('segment_audio', { project: d.id, segment: seg.segmentId });
    if (playing !== me) return;
    const buf = await audio.decodeAudioData(raw instanceof ArrayBuffer ? raw : new Uint8Array(raw).buffer);
    if (playing !== me) return;
    me.src = audio.createBufferSource(); me.src.buffer = buf; me.src.connect(audio.destination);
    me.src.onended = () => { if (playing === me) stopAudio(); };
    me.src.start();
  } catch (e) {
    if (playing !== me) return;
    stopAudio(); hint.textContent = e && e.body && e.body.code === 'AUDIO_NOT_FOUND' ? '这句的原声找不到了' : '这句放不出来，可以再点一次';
  }
}

// ---------- 退出 ----------
let hang = false;
const flushAll = () => Promise.all([...stores.values()].map(s => s.flush())).then(r => r.every(Boolean));
const unsaved = () => [...stores.values()].filter(s => s.unsaved);
const stay = () => { if ($('quit').open) $('quit').close(); invoke('quit_cancel'); };
$('qStay').onclick = stay;
$('quit').addEventListener('cancel', e => { e.preventDefault(); stay(); });   // Esc
$('qGo').onclick = () => invoke('quit_now');
listen('lemon://prepare-close', async e => {
  const requestId = e.payload.requestId;
  if (hang) { const t = Date.now(); while (Date.now() - t < 60000) { } }   // 只在自动测试里：真卡住主线程
  // 外壳最多等 1.5 秒；存草稿自己先限 1.2 秒，来不及或存不上就问用户，不悄悄丢掉修改
  const late = v => new Promise(r => setTimeout(() => r(v()), 1200));
  const [ok, busy] = await Promise.all([Promise.race([flushAll(), late(() => !unsaved().length)]), Promise.race([stillBusy(), late(() => busyIds.size > 0)])]);
  if (ok && !busy) return invoke('close_ack', { requestId, result: 'saved' });
  const why = (unsaved().find(s => s.state === 'error' && s.msg) || {}).msg;
  $('qt').textContent = ok ? '还有视频没处理完' : '有修改没存上';
  $('qp').textContent = (ok ? '' : '现在退出会丢掉这些修改。' + (why ? '原因：' + why.replace(/。$/, '') + '。' : '')) + (busy ? '退出后处理会停，下次打开可以接着做。' : '');
  if (!$('quit').open) $('quit').showModal();
  $('qStay').focus();
  await invoke('close_ack', { requestId, result: 'busy' });
});

// ---------- 服务状态、启动 ----------
let svcReady = false;
async function onService(s) {
  const was = svcReady; svc = s; svcReady = s.state === 'ready';
  if (svcReady ? was : svcWaiting() && list.state === 'ready') return;
  if (list.state !== 'ready') loadProjects();
  if (svcReady) for (const st of stores.values()) if (!doc || doc.store !== st || doc.state === 'ready') st.resume();
  if (doc && doc.state !== 'ready') loadDoc();
  if (svcReady && page === 'new') { if (temps.state !== 'ready') temps.state = 'idle'; draw(); }
}
addEventListener('blur', flushAll);
addEventListener('focus', () => readLook());
document.addEventListener('visibilitychange', () => { if (document.hidden) flushAll(); });

/** 自动测试：把页面上能看到的状态和按钮位置报给测试脚本，由脚本用真鼠标去点 */
function watch() {
  let last = '';
  setInterval(() => {
    const p = playing;
    if (p && p.src && !p.an) { p.an = audio.createAnalyser(); p.src.connect(p.an); p.t0 = audio.currentTime; }
    const wave = new Float32Array(2048); if (p && p.an) p.an.getFloatTimeDomainData(wave);
    const els = {}, e = $('e');
    for (const b of document.querySelectorAll('button, .srch, #e, #say, #film')) {
      const r = b.getBoundingClientRect(); if (!b.checkVisibility() || b.disabled) continue;
      els[b.id || b.title || (b.classList.contains('top') ? b.children[1].textContent : b.textContent.trim()) || b.type] = [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2)];
    }
    const v = $('film'), film = v && { t: +v.currentTime.toFixed(1), paused: v.paused, w: v.videoWidth, len: Math.round(v.duration || 0), bad: !$('vbad').hidden };
    const now = JSON.stringify({ film, note: ($('saynote') || {}).textContent, exp: ($('exnote') || {}).textContent, page, h1: $('m').querySelector('h1').textContent, text: $('m').textContent.slice(0, 400), side: $('its').textContent.slice(0, 400), menu: $('ui').hasAttribute('data-side'), saved: ($('saved') || {}).textContent, val: e && e.value, focus: !!e && document.activeElement === e, theme: H.dataset.theme, tier: H.dataset.tier,
      opaque: 'opaque' in H.dataset, w: innerWidth, over: document.documentElement.scrollWidth > innerWidth, playing: !!p, audio: audio && audio.state, sec: p && p.an ? +(audio.currentTime - p.t0).toFixed(2) : 0, level: +Math.max(...wave).toFixed(3), els });
    if (now !== last) { last = now; mark('see ' + now); }
  }, 100);
}
/** 自动测试：只有启动时带 LEMON_SELFTEST 才会动，平时直接返回 */
async function selftest(flags) {
  const f = Object.fromEntries(flags.split(',').filter(Boolean).map(kv => kv.split('=')));
  for (let i = 0; i < (+f.children || 0); i++) await invoke('spawn_test_child', { stubborn: f.stubborn === '1', orphan: f.orphan === '1' });
  if (f.hang === '1') hang = true;
  if (f.wall) { const [luma, sat] = f.wall.split(':').map(Number); testWall = { ok: true, luma, sat }; wallAt = 0; readLook(); }
  if (f.probe) { await mark('probe was ' + localStorage.getItem('probe')); localStorage.setItem('probe', f.probe); }
  if (f.pick) LemonPick.pickFile = async () => ({ path: f.pick });      // 不弹系统选文件窗口，直接当作选了这个文件
  if (f.tour) watch();
  if (f.update === 'go') updTest();
  if (f.edit || f.show) {   // edit=写进第一句，走真实的点开和输入事件
    openDoc('demo');
    while (!(doc && doc.state === 'ready' && doc.store.ready)) await new Promise(r => setTimeout(r, 20));
    const { store } = doc, cur = store.get('s1');
    await mark(`draft loaded rev=${store.rev} s1=${cur && cur.text || ''}`);
    if (f.edit) {
      doc.rows.get('s1').top.click();
      const ta = $('e'); ta.value = f.edit; ta.dispatchEvent(new InputEvent('input'));
      await mark('draft typed');
      if (f.blur) ta.dispatchEvent(new FocusEvent('blur'));
      const t = setInterval(() => { if (store.state === 'saved') { clearInterval(t); mark('draft saved rev=' + store.rev); } }, 10);
    }
  }
  await mark('selftest-done');
}
// 启动顺序：首屏骨架立刻画出 → 报「就绪」→ 其余全部异步，互不阻塞。
// 脚本跑到这里只说明 DOM 就位；两帧之后才算首帧画出，外壳此时撤掉原生骨架窗（外壳另有 10 秒兜底）。
draw(); mark('script');
// 骨架窗撤掉了才开始放开场动效，免得在它后面白放
requestAnimationFrame(() => requestAnimationFrame(() => mark('first-paint').then(LemonBoot.start, LemonBoot.start)));
setTimeout(async () => {
  if (localStorage.getItem('theme')) nativeTheme(localStorage.getItem('theme'));
  readLook();
  const flags = await invoke('selftest_flags'); testing = !!flags;
  if (testing) LemonBoot.end(true);
  if (testing) setTheme(sysDark.matches ? 'dark' : 'light');
  listen('lemon://service', e => onService(e.payload)).then(() => invoke('service_status')).then(onService);
  startMakeEvents(); startModelEvents(); startShelfEvents(); startWordsEvents(); startUpdateEvents(!testing);
  selftest(flags);
}, 0);
