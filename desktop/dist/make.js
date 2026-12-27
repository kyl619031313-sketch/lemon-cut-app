// 从新建到导出：新建剪辑、处理进度、成片、说一句修改、撤销、导出。
// 接口见《柠剪v2-全流程服务接口-v1》。本文件只放函数，启动和页面切换在 app.js。
const VIDEO_EXT = ['mp4', 'mov', 'm4v', 'mkv', 'avi', 'webm'];
/** 问一次服务。命令报错和没回应都变成同一种结果，页面不用各处接异常 */
const ask = (cmd, args) => invoke(cmd, args).then(r => r && r.body ? r : { status: 0, body: {} }, () => ({ status: 0, body: {} }));
const good = r => r.status >= 200 && r.status < 300;
const say = (r, other) => (r.body && r.body.msg) || other;
const busyIds = new Set();        // 正在处理的工程。退出前要提醒

// ---------- 新建剪辑 ----------
// 切去别的页再回来，选好的都还在
const fresh = () => ({ path: '', template: 'auto', script: '', msg: '', busy: false });
let neu = fresh(), temps = { state: 'idle', items: [], msg: '' };
const baseName = p => p.split(/[\\/]/).pop();
const isVideo = p => VIDEO_EXT.includes((p.split('.').pop() || '').toLowerCase());

async function loadTemplates() {
  if (temps.state === 'loading' || temps.state === 'ready') return;
  temps.state = 'loading';
  const r = await ask('templates_get');
  if (good(r) && Array.isArray(r.body.templates) && r.body.templates.length) {
    temps = { state: 'ready', items: r.body.templates, msg: '' };
    if (!temps.items.some(t => t.id === neu.template)) neu.template = r.body.default || temps.items[0].id;
  } else temps = { state: 'error', items: [], msg: say(r, '服务没有回应') };
  if (page === 'new') draw(); else if (doc) paintDoc();
}
/** 拖进来或选好的视频 */
function takeVideo(paths) {
  if (neu.busy || upd.locked || document.querySelector('dialog[open]')) return;
  const hit = paths.find(isVideo);
  if (hit) { neu.path = hit; neu.msg = paths.length > 1 ? '一次剪一条，先用这一条' : ''; }
  else neu.msg = '这个文件不是视频，换一条试试';
  if (page === 'new') draw(); else go('new');
}
async function chooseVideo() {
  const r = await LemonPick.pickFile({ title: '选一条口播视频', name: '视频', extensions: VIDEO_EXT });
  if (r.path) takeVideo([r.path]); else if (r.error) { neu.msg = r.error; if (page === 'new') draw(); }
}
const sketch = id => h('i.sk9.t-' + (/^[A-Z]$/.test(id) ? id : 'auto'), { 'aria-hidden': 'true' }, h('u'), h('b'), h('s'), h('em'));
/** 模板示意图：art/ 里画的原创插画人物，没有真人（重画：art/render.py）。没有图就画一个简图 */
function sample(id) {
  if (!/^(auto|[A-Z])$/.test(id)) return h('span.pic', {}, sketch(id));
  const i = h('img', { src: `pics/${id}.jpg`, alt: '', draggable: false }); i.onerror = () => i.replaceWith(sketch(id));
  return h('span.pic', {}, i);
}
function newPage() {
  if (temps.state === 'idle' && svc.state === 'ready') queueMicrotask(loadTemplates);
  const n = neu, has = !!n.path, chosen = () => (temps.items.find(t => t.id === n.template) || {}).name || '';
  const foot = () => has ? '模板：' + chosen() : '先放一条视频';
  const drop = h('button.drop' + (has ? '.has' : ''), { type: 'button', id: 'drop', disabled: n.busy, onclick: chooseVideo },
    has ? [h('span.ok', { 'aria-hidden': 'true' }, icon('ok')), h('b.name', { title: baseName(n.path) }, baseName(n.path)), h('span.sub', {}, '点这里换一条')]
      : [h('span.plus', { 'aria-hidden': 'true' }, icon('plus')), h('b', {}, '把视频拖到这里'), h('span.sub', {}, '或点一下选文件，只剪竖屏')]);
  const pick = t => h('button.tpl', { type: 'button', role: 'radio', 'aria-checked': String(t.id === n.template), disabled: n.busy, title: t.name, onclick: () => { n.template = t.id; for (const b of $('tpls').children) b.setAttribute('aria-checked', String(b.dataset.id === t.id)); $('nfoot').textContent = foot(); }, 'data-id': t.id },
    h('span.tick', { 'aria-hidden': 'true' }, icon('ok')), sample(t.id), h('span.cap', {}, h('span.nm', {}, t.name), h('span.sub', {}, t.desc)));
  const box = temps.state === 'ready' ? h('div.tpls', { id: 'tpls', role: 'radiogroup', 'aria-label': '模板' }, temps.items.map(pick))
    : temps.state === 'error' ? h('div.note', { role: 'alert', style: 'margin:0' }, h('p', {}, h('b', {}, '模板读不出来'), h('span.sub', { style: 'display:block' }, temps.msg)), btn('重试', async () => { temps.state = 'idle'; await invoke('service_retry'); loadTemplates(); }))
      : h('div', {}, skeleton());
  return h('div.glass.make', {}, h('h1', { tabIndex: -1 }, '新建剪辑'),
    h('section', {}, h('h2', {}, '你的视频'), drop, h('p.sub', { id: 'nmsg', role: 'status' }, n.msg), needModel(n.msg) ? modelBtn() : null),
    h('section', {}, h('h2', {}, '选模板'), box,
      h('label.lb', { for: 'script' }, h('h2', {}, '原文案'), h('span.sub', {}, '可以不填，填了字幕更准')),
      h('textarea', { id: 'script', placeholder: '把拍摄时念的稿子贴进来', maxLength: 20000, disabled: n.busy, oninput: e => { n.script = e.target.value; } }, n.script),
      h('div.go', {}, h('span.sub', { id: 'nfoot' }, foot()), btn(n.busy ? '正在准备…' : '开始剪辑', startMake, '.pri.big', { id: 'start', disabled: !has || n.busy || temps.state !== 'ready' }))));
}
async function startMake() {
  const n = neu; if (n.busy || !n.path) return;
  n.busy = true; n.msg = ''; draw();
  const r = await ask('project_create', { videoPath: n.path, template: n.template, script: n.script.trim() });
  n.busy = false;
  if (good(r) && r.body.project) {
    const p = r.body.project; neu = fresh();
    busyIds.add(p.id); began.set(p.id, Date.now());
    list.items = [p, ...list.items.filter(x => x.id !== p.id)]; list.state = 'ready';
    if (page === 'new') openDoc(p.id); else redraw();
    return;
  }
  // 没拿到回应时不知道建没建成，不自动再建一次
  n.msg = needModel('', r.body.code) ? '还没有配置 AI 密钥，配好再点开始' : r.status ? say(r, '没能开始，请再试一次') : '没收到回应。先看看最近工程里有没有这一条，没有再点一次';
  if (!r.status) loadProjects(true);
  if (page === 'new') draw();
}

// ---------- 处理进度 ----------
const began = new Map();          // 这次打开柠剪后开始处理的时间，只用来显示「已经做了多久」
// 服务的步骤 → 用户看得懂的四件事
const STAGES = [
  ['听懂内容', '正在听你说了什么', ['prepare', 'stabilize', 'audio', 'chunks']],
  ['剪掉废话', '正在去掉重复和口误', ['restarts', 'edit', 'cut', 'verify']],
  ['配字幕和画面', '正在安排字幕和画面', ['faces', 'matte', 'analyze', 'plan', 'qa']],
  ['合成视频', '正在合成视频，这一步最久', ['render', 'mix', 'publish', 'done']],
];
const stageOf = j => { const i = STAGES.findIndex(s => s[2].includes(j.stepKey)); return i < 0 ? Math.min(3, Math.floor((j.progress || 0) * 4)) : i; };
const pct = j => Math.max(0, Math.min(100, Math.round((j.progress || 0) * 100)));
function lasted(id) {
  const t = began.get(id); if (!t) return '';
  const s = Math.floor((Date.now() - t) / 1000); return '已经做了 ' + (s < 60 ? `${s} 秒` : `${Math.floor(s / 60)} 分 ${s % 60} 秒`);
}
function setJob(d, job) {
  d.job = { state: 'idle', progress: 0, ...job };
  if (d.job.state === 'running') busyIds.add(d.id); else { busyIds.delete(d.id); began.delete(d.id); }
}
function workPage() {
  const d = doc, bad = d.job.state === 'failed';
  const head = h('h1', { id: 'dtitle', tabIndex: -1 }, titleOf(d.id));
  if (bad) return h('section.glass.work', {}, head, blank('这条没做完', (d.job.error || '处理中断了。') + (d.job.canResume ? '做好的部分都还在。' : ''), h('div', {},
    h('div.two', {}, needModel(d.job.error, d.job.errorCode) ? modelBtn('.pri.big') : null, btn(d.job.canResume ? '接着做' : '重新做', () => again(d), needModel(d.job.error, d.job.errorCode) ? '.big' : '.pri.big', { id: 'again' })), h('p.sub', { id: 'wmsg', role: 'status' }))));
  queueMicrotask(() => { if (doc === d) paintWork(d); });
  return h('section.glass.work', {}, head, h('h2', { id: 'wnow', role: 'status' }), h('p.sub', { id: 'wtime' }),
    h('div.bar', { id: 'wbar', role: 'progressbar', 'aria-label': '处理进度', 'aria-valuemin': '0', 'aria-valuemax': '100' }, h('i')),
    h('ol.steps', {}, STAGES.map(s => h('li', {}, h('i', { 'aria-hidden': 'true' }), s[0]))),
    h('p.sub', { id: 'wmsg' }, '可以先去看别的工程，别退出柠剪就行。做好后自动显示成片。'));
}
function paintWork(d) {
  if (!$('wbar')) return;
  const j = d.job, at = stageOf(j), p = pct(j);
  if ($('wnow').textContent !== STAGES[at][1]) $('wnow').textContent = STAGES[at][1];
  $('wtime').textContent = [`${p}%`, lasted(d.id), d.lost ? '暂时问不到进度，正在重试' : ''].filter(Boolean).join(' · ');
  $('wbar').setAttribute('aria-valuenow', String(p)); $('wbar').firstChild.style.width = Math.max(3, p) + '%';
  $('wbar').classList.toggle('still', !!d.lost);
  [...document.querySelectorAll('.steps li')].forEach((li, i) => { li.className = i < at ? 'done' : i === at ? 'on' : ''; });
}
async function again(d) {
  $('again').disabled = true;
  const r = await ask(d.job.canResume ? 'job_resume' : 'job_start', { project: d.id });
  if (doc !== d) return;
  if (good(r) || r.status === 409) { began.set(d.id, Date.now()); return loadDoc(); }
  $('again').disabled = false; const lack = needModel(r.body.msg, r.body.code);
  $('wmsg').replaceChildren(say(r, '没有回应，请再点一次'), ...(lack && !needModel(d.job.error, d.job.errorCode) ? [' ', modelBtn()] : []));
}
/** 每秒问一次进度。离开这个工程就停 */
function poll(d) {
  clearTimeout(d.timer);
  d.timer = setTimeout(async () => {
    const r = await ask('job_get', { project: d.id });
    if (doc !== d) return;
    d.lost = !good(r); if (good(r)) setJob(d, r.body);
    const st = d.job.state;
    if (d.state === 'work') {
      if (st === 'running') { paintWork(d); return poll(d); }
      return st === 'done' ? loadDoc() : draw();
    }
    if (st === 'running') { paintFilm(d); return poll(d); }
    await refreshFilm(d);
  }, 1000);
}

// ---------- 成片：视频、更新、说一句、撤销、导出 ----------
const working = d => d.job.state === 'running' || !!d.sending;
function takeFilm(d, r) {
  if (good(r)) d.film = { ready: false, canUndo: false, ...r.body, bad: '' };
  else d.film = { ...(d.film || { ready: false }), bad: r.status === 404 ? '' : say(r, '服务没有回应') };
}
function filmPane(d) {
  const f = d.film;
  if (d.state === 'loading') return h('div.vbox', {}, h('div.vmsg', {}, '正在打开…'));
  if (!f.ready) return h('div.vbox', {}, h('div.vmsg', {}, f.bad ? [h('b', {}, '成片读不出来'), h('span', {}, f.bad), btn('重试', () => loadDoc())] : [h('b', {}, '还没有成片'), btn('开始剪辑', () => again(d), '', { id: 'again' }), h('span', { id: 'wmsg', role: 'status' })]));
  const v = d.video = h('video', { id: 'film', playsInline: true, preload: 'metadata', src: filmSrc(f), disablePictureInPicture: true, 'aria-label': '成片' });
  v.addEventListener('play', stopAudio);
  v.addEventListener('timeupdate', () => followRow(d));
  v.addEventListener('error', () => { if (doc === d && d.video === v) $('vbad').hidden = false; });
  v.addEventListener('loadeddata', () => { if (doc === d) $('vbad').hidden = true; });
  return h('div.vbox', {}, v, controls(d, v), h('div.vtag', { id: 'vtag', role: 'status', hidden: true }),
    h('div.vmsg', { id: 'vbad', hidden: true }, h('b', {}, '视频放不出来'), btn('重试', () => { $('vbad').hidden = true; v.src = filmSrc(d.film, Date.now()); })));
}
/** 播放条：播放、当前时间、拖动、总长、静音 */
function controls(d, v) {
  const flip = () => v.paused ? v.play().catch(() => 0) : v.pause();
  const play = h('button', { type: 'button', id: 'vplay', title: '播放', 'aria-label': '播放', onclick: flip }, icon('play', 'yes'), icon('pause', 'no')), mute = h('button', { type: 'button', id: 'vmute', title: '静音', 'aria-label': '静音', 'aria-pressed': 'false', onclick: () => { v.muted = !v.muted; } }, icon('vol', 'yes'), icon('mute', 'no'));
  const now = h('span', {}, '0:00'), all = h('span', {}, ''), seek = h('input', { type: 'range', id: 'vseek', min: '0', max: '0', step: '0.05', value: '0', 'aria-label': '播放位置' });
  const paint = () => { const len = v.duration || 0; seek.max = String(len); seek.value = String(v.currentTime); seek.style.setProperty('--at', (len ? v.currentTime / len * 100 : 0) + '%'); now.textContent = clock(v.currentTime * 1000); all.textContent = len ? clock(len * 1000) : ''; seek.setAttribute('aria-valuetext', now.textContent); };
  const onoff = () => { play.toggleAttribute('data-on', !v.paused); play.title = v.paused ? '播放' : '暂停'; play.setAttribute('aria-label', play.title); };
  seek.oninput = () => { v.currentTime = +seek.value; paint(); };
  v.addEventListener('click', flip);
  for (const e of ['timeupdate', 'loadedmetadata', 'seeked']) v.addEventListener(e, paint);
  for (const e of ['play', 'pause', 'ended', 'emptied']) v.addEventListener(e, onoff);
  v.addEventListener('volumechange', () => { mute.toggleAttribute('data-on', v.muted); mute.setAttribute('aria-pressed', String(v.muted)); });
  return h('div.ctl', {}, play, now, seek, all, mute);
}
const filmSrc = (f, x) => f.videoUrl + '?v=' + (f.revision || 0) + (x ? '-' + x : '');
/** 放到哪句，文稿里哪句亮起来 */
function followRow(d) {
  if (doc !== d || !d.video) return;
  const ms = d.video.currentTime * 1000, now = d.segs.find(s => s.outStartMs != null && ms >= s.outStartMs && ms < s.outEndMs);
  if ((now && now.segmentId) === d.now) return;
  const was = d.rows.get(d.now), r = now && d.rows.get(now.segmentId);
  d.now = now && now.segmentId;
  if (!d.open && $('say') && $('say').value) paintFilm(d);
  if (was) was.el.classList.remove('now');
  if (r) { r.el.classList.add('now'); if (!d.open && !d.video.paused && d.now !== d.segs.find(s => !s.cut)?.segmentId) r.el.scrollIntoView({ block: 'nearest' }); }
}
function jumpTo(d, seg) {
  if (d.video && seg.outStartMs != null) { d.video.pause(); d.video.currentTime = seg.outStartMs / 1000 + 0.01; }
}
/** 出了新片：换视频、留在原来的位置；文稿时间和草稿一起更新 */
async function refreshFilm(d) {
  const old = d.film.revision, [f, s] = await Promise.all([ask('preview_get', { project: d.id }), ask('segments_get', { project: d.id })]);
  if (doc !== d) return;
  takeFilm(d, f);
  if (good(s) && Array.isArray(s.body.segments)) {
    for (const x of s.body.segments) { const seg = d.segs.find(o => o.segmentId === x.segmentId); if (seg) Object.assign(seg, x); }
  }
  // 说一句和撤销会改草稿：没有没存上的字时，跟着服务换成最新的
  if (d.reread && !d.store.unsaved) { d.reread = false; await d.store.load(); if (doc !== d) return; }
  if (d.video && d.film.ready && d.film.revision !== old) {
    const v = d.video, t = v.currentTime; v.src = filmSrc(d.film);
    v.addEventListener('loadedmetadata', () => { v.currentTime = Math.min(t, v.duration || t); }, { once: true });
  }
  if (d.last && d.last.state === 'doing') d.last.state = d.job.state === 'failed' ? 'failed' : 'done';
  paintDoc();
}
/** 改过的字还没进视频 */
const stale = d => d.film.ready && d.store.ready && d.store.state === 'saved' && d.store.rev > (d.film.appliedDraftRev || 0) && (d.store.edits.size > 0 || d.film.appliedDraftRev > 0);
const quote = t => `「${String(t).replace(/[|\n]/g, ' ')}」`;

/** 说一句、更新视频、撤销走同一条路：先存好字，再发，发完等新片 */
async function change(d, kind, cmd, args) {
  if (working(d)) return false;
  d.sending = kind; d.saymsg = ''; paintFilm(d);
  const saved = await d.store.flush();
  if (doc !== d) return false;
  const r = saved ? await ask(cmd, { project: d.id, ...args() }) : null;
  if (doc !== d) return false;
  d.sending = '';
  if (!r) d.saymsg = '有修改还没存上，先处理好上面的提示';
  else if (good(r)) {
    const c = r.body.changed;
    d.last = { kind, state: 'doing', ai: r.body.mode === 'ai', text: r.body.mode === 'ai' ? String(r.body.reply || '') : c && c.after != null ? `${quote(c.before)}改成${quote(c.after)}` : '' };
    d.reread = true; d.film.canUndo = !!r.body.canUndo; d.exported = null;
    began.set(d.id, Date.now()); setJob(d, r.body.job || { state: 'running' });
    if (!d.store.unsaved) { await d.store.load(); if (doc !== d) return true; }
    if (d.job.state === 'running') poll(d); else await refreshFilm(d);
  } else if (r.status === 0) { d.reread = true; d.saymsg = '没收到回应，正在核对改没改成'; paintFilm(d); await recheck(d); return false; }
  else d.saymsg = { TARGET_NOT_FOUND: '没找到要改的是哪一处。点一下那句话，或者把原话写上', JOB_RUNNING: '上一处还在改，等它做完再说', NOTHING_TO_UNDO: '已经是最早的样子了', REV_CONFLICT: '文稿刚在别处改过，请重新打开这个工程', PLAN_CONFLICT: '等的时候这条视频有了别的改动，这次没有改。再点一次就行', AI_NOT_CONFIGURED: '还没有配置 AI 密钥。把 A 改成 B 这种直接改字不受影响', QA_CHECK_FAILED: '这样改画面会出问题，没有改，视频还是原来的。换个说法再试' }[r.body.code] || say(r, '没改成，请再试一次');
  if (doc === d) paintFilm(d);
  return !!r && good(r);
}
/** 没拿到回应：先看服务实际做了没有，不重复发 */
async function recheck(d) {
  const j = await ask('job_get', { project: d.id }); if (doc !== d) return;
  if (!good(j)) { d.saymsg = '服务没有回应，过一会儿再看看'; return paintFilm(d); }
  setJob(d, j.body); d.saymsg = '';
  if (d.job.state === 'running') { d.last = { kind: 'say', state: 'doing', text: '' }; paintFilm(d); return poll(d); }
  const rev = d.film.revision; await refreshFilm(d);
  if (doc === d && d.film.revision === rev) { d.saymsg = '刚才没改成，可以再点一次'; paintFilm(d); }
}
/** 「这里」指哪句：点开的那句，没点开就是视频正放到的那句。说了第几句、整片的事、或把 A 改成 B 时不硬套 */
function targetOf(d, text) {
  if (d.wide || /第\s*[\d一二三四五六七八九十百]+\s*[句条]/.test(text) || /配乐|背景音|音乐|变声|全片|整片|整条|整个视频|所有|全部|每一?句/.test(text)) return null;
  if (d.open) return d.rows.get(d.open) || null;
  if (!text || (/把.+(改成|换成|改为)/.test(text) && !/这/.test(text))) return null;
  return d.rows.get(d.now) || null;
}
async function sendSay(d) {
  const box = $('say'), text = box.value.trim(); if (!text || working(d)) return;
  const hit = targetOf(d, text), target = hit ? { type: 'subtitle', segmentId: hit.seg.segmentId } : null;
  if (await change(d, 'say', 'edit_command', () => ({ instruction: text, target })) && $('say')) { $('say').value = ''; d.wide = false; paintFilm(d); }
}
const undoLast = d => change(d, 'undo', 'edit_undo', () => ({}));
const applyWords = d => change(d, 'words', 'draft_apply', () => ({ rev: d.store.rev }));
async function retryChange(d) {
  const r = await ask('job_resume', { project: d.id }); if (doc !== d) return;
  if (good(r) || r.status === 409) { d.last = { ...(d.last || { kind: 'say', text: '' }), state: 'doing' }; setJob(d, { ...r.body, state: 'running' }); began.set(d.id, Date.now()); poll(d); }
  else d.saymsg = say(r, '没有回应，请再点一次');
  paintFilm(d);
}
let exportsOn = 0;      // 离开这个工程后还在导出的也算
async function exportFilm(d) {
  if (d.exporting || working(d)) return;
  d.exporting = true; d.exported = null; exportsOn++; paintFilm(d);
  let r; try { await d.store.flush(); r = await ask('video_export', { project: d.id }); } finally { exportsOn--; }
  d.exporting = false; if (doc !== d) return;
  d.exported = good(r) ? { name: r.body.fileName, folder: r.body.folder, old: stale(d) || d.store.unsaved }
    : { err: r.status ? say(r, '没导出来，请再试一次') : '没收到回应。先看看导出的文件夹里有没有，没有再导一次' };
  paintFilm(d);
}
function sayBar(d) {
  return h('form.say', { id: 'saybar', onsubmit: e => { e.preventDefault(); sendSay(d); } }, h('div', { id: 'saynote' }),
    h('div.sayrow', {}, h('input', { id: 'say', type: 'text', maxLength: 200, autocomplete: 'off', 'aria-label': '说一句要改什么', placeholder: '说一句要改什么，比如：这里字大一点', onfocus: () => { if (d.video) d.video.pause(); }, oninput: () => paintFilm(d) }),
      h('button.btn', { type: 'submit', id: 'saygo', title: '改', 'aria-label': '改' }, icon('send'))));
}
/** 只更新会变的几处，不重建视频和正在改的那句 */
function paintFilm(d) {
  if (doc !== d || !$('export')) return;
  const f = d.film, w = working(d), think = d.sending === 'say', old = stale(d), L = d.last;
  const ex = $('export'); ex.disabled = !f.ready || w || !!d.exporting; relabel(ex, d.exporting ? '正在导出…' : '导出');
  const p = list.items.find(x => x.id === d.id) || {}, tpl = temps.items.find(t => t.id === p.template); $('tname').textContent = f.ready && tpl ? '模板：' + tpl.name : '';
  $('undo').hidden = !f.ready || !f.canUndo; $('undo').disabled = w;
  ex.title = w ? '视频更新好就能导出' : '';
  const put = (box, key, make) => { if (box && box.dataset.key !== key) { box.dataset.key = key; box.replaceChildren(...make().filter(Boolean)); } };
  const E = d.exported;
  put($('exnote'), E ? JSON.stringify(E) : '', () => !E ? [] : [h('div.exp', { role: E.err ? 'alert' : 'status' }, h('p', {},
    h('b', {}, E.err ? '没有导出' : '已导出 ' + E.name), h('span.sub', {}, E.err || `在「${E.folder}」里。` + (E.old ? '刚改的字还没进视频，要的话先点「更新视频」再导一次。' : ''))),
    E.err ? null : btn('在访达里看', async e => { const b = e.currentTarget; try { await invoke('reveal_export'); } catch (x) { b.closest('.exp').querySelector('.sub').textContent = String(x && x.message || x); } }))]);
  if ($('vtag')) { $('vtag').hidden = !w; $('vtag').textContent = think ? '正在想怎么改…' : w ? `正在更新视频${d.job.state === 'running' && pct(d.job) ? ' ' + pct(d.job) + '%' : '…'}` : ''; }
  if (!f.ready || !$('say')) return;
  $('say').disabled = w; $('saygo').disabled = w || !$('say').value.trim();
  const say1 = $('say').value.trim(), hit = targetOf(d, say1), could = d.wide ? targetOf({ ...d, wide: false }, say1) : hit, target = could ? could.nth : 0;
  const kind = w ? 'w' : d.saymsg ? 'm' : L && L.state === 'failed' ? 'f' : old ? 'o' : L && L.state === 'done' ? 'd' : '';
  put($('saynote'), [kind, needModel(d.job.error, d.job.errorCode), think, d.saymsg, L && L.text, L && L.kind, target, d.wide, d.lost].join('|'), () => [
    kind === 'w' && think ? h('p.sub.busy', { role: 'status' }, '正在想怎么改，视频先不动') :
    kind === 'w' ? h('p.sub.busy', { role: 'status' }, (L && L.text ? L.text.replace(/[。.]$/, '') + '。' : '') + (d.lost ? '暂时问不到进度，正在重试' : '正在更新视频，其他地方不动')) :
    kind === 'm' ? needModel(d.saymsg) ? h('div.ln', { role: 'alert' }, h('p', {}, d.saymsg), modelBtn()) : h('p', { role: 'alert' }, d.saymsg) :
    kind === 'f' ? h('div.ln', { role: 'alert' }, h('p', {}, needModel(d.job.error, d.job.errorCode) ? '还没有配置 AI 密钥，视频没更新，现在放的还是上一版' : '视频没更新成，现在放的还是上一版'), needModel(d.job.error, d.job.errorCode) ? modelBtn() : null, btn('再试一次', () => retryChange(d))) :
    kind === 'o' ? h('div.ln', { role: 'status' }, h('p', {}, '改过的字还没进视频'), btn('更新视频', () => applyWords(d), '', { id: 'apply' })) :
    kind === 'd' ? h('p', { role: 'status' }, L.kind === 'undo' ? '已撤销，视频退回上一版' : L.ai && L.text ? '改好了。' + L.text : L.text ? '改好了：' + L.text : '视频已更新') : null,
    target && !w ? h('button.chip', { type: 'button', 'aria-pressed': String(!d.wide), onclick: () => { d.wide = !d.wide; paintFilm(d); } }, `只改第 ${target} 句`) : null]);
}

// ---------- 启动时接上 ----------
function startMakeEvents() {
  const over = on => document.body.toggleAttribute('data-over', on && !neu.busy);
  listen('tauri://drag-enter', () => over(true));
  listen('tauri://drag-leave', () => over(false));
  listen('tauri://drag-drop', e => { over(false); takeVideo((e.payload && e.payload.paths) || []); });
}
/** 退出前核对还有没有在处理的 */
const stillBusy = () => Promise.all([...busyIds].map(id => ask('job_get', { project: id }).then(r => !good(r) || r.body.state === 'running'))).then(a => a.some(Boolean));
