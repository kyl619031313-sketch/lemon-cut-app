// 应用内更新：顶栏小提示、右上角说明卡、设置里的版本。查、下载、安装都由外壳做，这里只显示和发起。
// 接口见 Shared/剪辑工具开发/柠剪v2-应用内更新接口-v1.md。更新说明一律当纯文字显示。
const upd = { s: { phase: 'idle', currentVersion: '' }, open: false, shown: false, want: false, hold: '', timer: 0, key: '', at: 'home' };
const LATER = 864e5, UPD_TEXT = { BUSY: 1, UNSAVED: 1 };
const updCall = name => invoke(name).then(takeUpdate, () => takeUpdate({ ...upd.s, phase: 'failed', error: { step: name.slice(7), code: 'UNKNOWN', msg: '软件没有回应，可以再试一次。' } }));
const mb = n => (n / 1048576).toFixed(1);
const updPct = s => s.totalBytes > 0 ? Math.min(100, Math.floor(s.receivedBytes / s.totalBytes * 100)) : null;
/** 点过「稍后再说」：同一个版本一天内不再弹，设置图标上留个小点 */
const snoozed = s => { const [v, t] = (pref.get('updLater') || '').split('|'); return v === s.newVersion && Date.now() - t < LATER; };
/** 正在用得着提醒的时候才算有事；后台没查到不打扰 */
const updNews = s => ['available', 'downloading', 'ready', 'installing'].includes(s.phase) || (s.phase === 'failed' && !!s.error && s.error.step !== 'check');

function takeUpdate(s) {
  if (!s || !s.phase) return;
  const was = upd.s.phase; upd.s = s;
  if (s.phase === 'ready' && s.error && UPD_TEXT[s.error.code]) holdUpdate(s.error.code === 'BUSY' ? 'busy' : 'unsaved');
  else if (s.phase === 'ready' && was !== 'ready' && upd.want) installUpdate();
  if (s.phase === 'failed') { upd.want = false; lockUpdate(false); }
  if (s.phase === 'installing') lockUpdate(true);
  if (testing) mark(`update ${s.phase} cur=${s.currentVersion} new=${s.newVersion || ''} err=${(s.error || {}).code || ''}`);
  if (s.phase !== 'ready' && s.phase !== 'installing') { upd.hold = ''; clearTimeout(upd.timer); }
  // 只在首页自己打开一次；正在改稿、看成片时只在顶栏留一个小提示
  if (s.phase === 'available' && !upd.shown && !snoozed(s) && page === 'home' && !document.querySelector('dialog[open]')) upd.open = upd.shown = true;
  paintUpdate();
}
/** 装之前锁住界面：改字、新建、拖入、说一句、撤销、导出、切工程都停；没装成一定要放开 */
function lockUpdate(on) { upd.locked = on; $('ui').inert = on; }
const within = (p, ms, v) => Promise.race([p, new Promise(r => setTimeout(r, ms, v))]);
/** 有没有正在做的事：处理视频、刚点了开始、正在发送修改、正在导出。返回 '' 没有 / 'busy' 有 / 'unknown' 查不到，查不到也不装 */
async function updBusy() {
  if (neu.busy || exportsOn > 0 || (doc && working(doc))) return 'busy';
  if (busyIds.size && svc.state !== 'ready') return 'busy';
  // 新装、还没设置草稿服务：没有服务可问。手上什么都没开着才放行，由外壳再核一遍；其他连不上的情况照样不装
  if (svc.state === 'unconfigured') return doc || stores.size ? 'unknown' : '';
  if (svc.state !== 'ready') return 'unknown';
  const r = await within(ask('projects_get'), 5000, null); if (!r || !good(r) || !Array.isArray(r.body.projects)) return 'unknown';
  for (const p of r.body.projects) if (p.status === 'running') busyIds.add(p.id);
  const on = await within(Promise.all([...busyIds].map(id => ask('job_get', { project: id }))), 5000, null);
  if (!on) return 'unknown';
  return on.some(x => good(x) && x.body.state === 'running') ? 'busy' : on.some(x => !good(x)) ? 'unknown' : '';
}
function holdUpdate(why) {
  upd.hold = why; clearTimeout(upd.timer); lockUpdate(false);
  if (why === 'busy') upd.timer = setTimeout(async () => {
    const st = await updBusy();
    if (upd.s.phase !== 'ready' || upd.hold !== 'busy') return;      // 等的时候用户自己又点了安装
    if (st) return holdUpdate('busy');
    upd.hold = 'done'; paintUpdate();      // 剪完了只提醒，不自己重启：这时人可能正在看成片
  }, 3000);
  paintUpdate();
}
async function installUpdate(force) {
  if (upd.going || upd.s.phase !== 'ready') return;
  upd.going = true; upd.hold = 'go'; lockUpdate(true); paintUpdate();
  try {
    // 顺序不能换：先锁，再存，最后查任务；存的那一会儿不会再冒出新任务
    if (!await within(flushAll(), 3000, false)) return holdUpdate(unsaved().some(s => s.state === 'conflict') ? 'conflict' : 'unsaved');
    if (force !== true && (neu.path || neu.script.trim()) && !neu.busy) return holdUpdate('form');
    const st = await updBusy(); if (st) return holdUpdate(st);
    const s = await within(invoke('update_install'), 60000, null);
    if (s && s.phase) return takeUpdate(s);
    noInstall();
  } catch { noInstall(); } finally { upd.going = false; if (upd.s.phase !== 'installing') lockUpdate(false); paintUpdate(); }
}
const noInstall = () => takeUpdate({ ...upd.s, phase: 'failed', error: { step: 'install', code: 'UNKNOWN', msg: '软件没有回应。' } });
const startUpdate = () => { upd.want = true; return updCall('update_download'); };
const retryUpdate = () => { const st = (upd.s.error || {}).step; return st === 'check' ? updCall('update_check') : startUpdate(); };
function later() { if (upd.s.phase === 'available') pref.set('updLater', upd.s.newVersion + '|' + Date.now()); upd.open = false; if ($('set').open) $('set').close(); paintUpdate(); }

/** 说明卡和设置里用同一份内容。返回 [标题, 说明, 其他内容, 按钮] */
function updView(s, inSet) {
  const v = s.newVersion ? ' ' + s.newVersion : '', gold = inSet ? '.pri' : '', hide = inSet ? null : btn('收起', () => { upd.open = false; paintUpdate(); });
  const checked = s.checkedAt ? '上次检查：' + when(s.checkedAt) : '';
  const again = text => btn(text, () => updCall('update_check'), '', { id: 'updCheck' });
  switch (s.phase) {
    case 'checking': return ['正在检查…', '', null, [btn('检查更新', null, '', { disabled: true })]];
    case 'latest': return ['已经是最新版', checked, null, [again('检查更新')]];
    case 'available': {
      const all = (s.notes || '').split(/\r?\n/).map(x => x.replace(/^\s*[-*•·]\s*/, '').trim()).filter(Boolean), few = all.slice(0, 4);
      return ['有新版' + v, '', [few.length ? h('ul.notes', {}, few.map(x => h('li', {}, x)), all.length > 4 ? h('li.more', {}, `还有 ${all.length - 4} 条`) : null) : null, h('p.sub', {}, '下载好会自动重启，修改会先存好。')], [btn('稍后再说', later), btn('更新', startUpdate, gold)]];
    }
    case 'downloading': {
      const p = updPct(s), size = s.totalBytes > 0 ? `${mb(s.receivedBytes)} / ${mb(s.totalBytes)} MB` : `已下载 ${mb(s.receivedBytes || 0)} MB`;
      return ['正在下载新版' + v, '可以接着用，下好会自动重启。', h('div.dl', {}, h('div.bar', { role: 'progressbar', 'aria-label': '下载进度', 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': p == null ? null : String(p) }, h('i', { style: `width:${p == null ? 100 : p}%` })), h('span.sub', {}, size, p == null ? null : h('b', {}, p + '%'))), [hide]];
    }
    case 'ready':
      if (upd.hold === 'busy') return ['新版下好了，等剪完再装', '有视频正在处理或导出，现在重启会中断。剪完会在这里提醒你。', null, [hide, btn('重启安装', () => installUpdate())]];
      if (upd.hold === 'unknown') return ['查不到有没有视频在处理，先不装', '免得中断剪片。过一会儿再试。', null, [hide, btn('再试一次', () => installUpdate(), gold)]];
      if (upd.hold === 'conflict') return ['有草稿要先选留哪一份', '选好以后再装，免得丢掉修改。', null, [hide, btn('再试一次', () => installUpdate(), gold)]];
      if (upd.hold === 'form') return ['新建剪辑还没点开始', '现在重启，选好的视频和贴的原文案要重新来。', null, [hide, btn('仍要重启', () => installUpdate(true))]];
      if (upd.hold === 'unsaved') return ['有修改没存上，先不装', '存好以后再装，免得丢掉。', null, [hide, btn('再试一次', () => installUpdate(), gold)]];
      if (upd.hold === 'go') return ['正在准备安装…', '', null, []];
      return [upd.hold === 'done' ? '剪完了，可以装新版了' : `新版${v} 下好了`, '重启一下就好，修改会先存好。', null, [hide, btn('重启安装', () => installUpdate(), gold)]];
    case 'installing': return ['正在安装新版' + v, '马上自动重启，请不要关机。', null, []];
    case 'failed': {
      const e = s.error || {}, t = { check: '没查到更新', download: '新版没下载成', install: '新版没装上' }[e.step] || '更新没成功';
      return [t, (e.msg || '') + (e.step === 'check' ? '' : '现在的版本可以照常用。'), null, [hide, btn('重试', retryUpdate, e.step === 'check' ? '' : gold)], true];
    }
    default: return ['还没有检查过更新', '', null, [again('检查更新')]];
  }
}
function paintUpdate() {
  const s = upd.s, news = updNews(s), quiet = s.phase === 'available' && snoozed(s);
  const busyNow = !!upd.locked;
  const pill = $('upd'), p = updPct(s);
  pill.hidden = !news || quiet;
  pill.textContent = s.phase === 'downloading' ? '下载中' + (p == null ? '' : ` ${p}%`) : s.phase === 'failed' ? '更新没成功' : s.phase === 'installing' ? '正在安装' : s.phase === 'ready' ? (upd.hold === 'busy' ? '剪完再装新版' : '可以装新版了') : '有新版';
  pill.setAttribute('aria-expanded', String(upd.open && news)); $('gear').toggleAttribute('data-dot', news);
  $('gear').title = news ? '设置（有新版）' : '设置';
  const card = $('updcard'); card.hidden = !(news && (upd.open || busyNow));
  // 内容没变就不重画，免得按钮焦点丢掉；下载时每次只换数字
  const key = JSON.stringify([s, upd.hold, new Date().toDateString()]); if (key === upd.key) return; upd.key = key;
  for (const [box, inSet] of [[card, false], [$('setupd'), true]]) {
    const [t, sub, more, acts, bad] = updView(s, inSet), a = document.activeElement, had = box.contains(a) && a.textContent;
    const live = box.querySelector('.dl');
    if (s.phase === 'downloading' && live) {
      live.querySelector('i').style.width = (p == null ? 100 : p) + '%'; if (p != null) live.querySelector('.bar').setAttribute('aria-valuenow', String(p));
      live.querySelector('.sub').replaceWith(more.querySelector('.sub')); continue;
    }
    box.replaceChildren(...[h('div', { role: bad ? 'alert' : 'status' }, h('h2', {}, t), sub ? h('p.sub', {}, sub) : null), ...[more].flat(), acts.some(Boolean) ? h('div.r', {}, acts.filter(Boolean)) : null].filter(Boolean));
    if (had) { const b = [...box.querySelectorAll('button:enabled')].find(x => x.textContent === had) || box.querySelector('button:enabled'); if (b) b.focus({ preventScroll: true }); }
  }
  $('ver').textContent = s.currentVersion || '未知';
}
/** 换页时把说明卡收起来，不挡着改稿 */
function updPage() { if (upd.at !== page) { upd.at = page; if (upd.open) { upd.open = false; paintUpdate(); } } }
/** 自动测试 LEMON_SELFTEST="update=go"：查到新版就下载，下好就装；和用户点按钮走同一段代码。装完重开后查到已是最新就停 */
async function updTest() { await updCall('update_check'); if (upd.s.phase === 'available') await startUpdate(); }
function startUpdateEvents(auto) {
  $('upd').onclick = () => { upd.open = !upd.open; paintUpdate(); };
  $('gear').onclick = () => { upd.open = false; paintUpdate(); $('set').showModal(); };
  $('setx').onclick = () => $('set').close();
  $('set').addEventListener('click', e => { if (e.target === $('set')) $('set').close(); });
  listen('lemon://update', e => takeUpdate(e.payload));
  invoke('update_state').then(takeUpdate, () => { });
  if (!auto) return;
  const look = () => { if (['idle', 'latest', 'available'].includes(upd.s.phase) || (upd.s.phase === 'failed' && (upd.s.error || {}).step === 'check')) updCall('update_check'); };
  setTimeout(look, 8000); setInterval(look, 6 * 36e5);
}
