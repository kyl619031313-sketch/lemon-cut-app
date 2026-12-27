// 最近工程的归档和找回。Mac 和 Windows 用同一份。
// 归档只让服务清掉能重新生成的抠像和渲染缓存；能不能归档、缓存多大都以服务给的为准，没给就不出按钮。
const shelf = { on: false, p: null, busy: false };      // on：左栏正在看「已归档」
const sizeOf = n => n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : n >= 1e6 ? Math.round(n / 1e6) + ' MB' : '不到 1 MB';
const canShelve = p => p.canArchive === true && p.archived !== true && p.status !== 'running' && !busyIds.has(p.id);
function shelfSay(text, bad) {
  const n = $('sidemsg'); n.setAttribute('role', bad ? 'alert' : 'status'); n.toggleAttribute('data-bad', !!bad); n.textContent = text;
}
/** 左栏的标题和最底下那个切换按钮 */
function paintShelf() {
  const n = list.old.length;
  if (list.state === 'ready' && !n) shelf.on = false;
  $('sideh').textContent = shelf.on ? '已归档' : '最近工程';
  const b = $('shelf'); b.hidden = !n || list.state !== 'ready';
  b.textContent = shelf.on ? '回到最近工程' : `已归档 ${n} 个`;
}
function openShelf(on) { shelf.on = on; shelfSay(''); paintSide(); $('its').scrollTop = 0; }
const shelveBtn = p => canShelve(p) && h('button.ic.shv', { type: 'button', title: '归档 ' + p.title, 'aria-label': '归档 ' + p.title, onclick: () => askShelve(p) }, icon('box'));
const oldItem = p => h('div.it.old', {}, h('span.sw', { 'aria-hidden': 'true' }),
  h('span', {}, h('b', { title: p.title }, p.title), h('span.sub', {}, when(p.updatedAt))),
  btn('恢复', e => unshelve(p, e.currentTarget), '', { title: '恢复 ' + p.title }));

function arcSay(text) { $('arcmsg').textContent = text; }
function arcBusy(on) { shelf.busy = on; $('arcNo').disabled = $('arcGo').disabled = on; $('arcGo').textContent = on ? '正在归档…' : '归档'; }
function askShelve(p) {
  shelf.p = p; shelfSay(''); arcSay(''); arcBusy(false);
  $('arct').textContent = `归档《${p.title}》？`;
  $('arcp').textContent = p.cacheBytes > 0 ? `只清理抠像和渲染缓存，能腾出约 ${sizeOf(p.cacheBytes)}。以后要用时会重新生成，需要等一会儿。`
    : p.cacheBytes === 0 ? '这个工程没有可清理的缓存，归档不会腾出空间，只是从最近工程里收起来。' : '只清理抠像和渲染缓存，有缓存才会腾出空间。以后要用时会重新生成，需要等一会儿。';
  $('arc').showModal(); $('arcNo').focus();
}
async function shelve() {
  const p = shelf.p; if (!p || shelf.busy) return;
  arcBusy(true); arcSay('');
  // 正在改的字先存好。没存上就不归档
  const store = stores.get(p.id);
  if (store && !await store.flush()) { arcBusy(false); arcSay('这个工程有修改没存上，先回去处理好再归档'); return; }
  const r = await ask('project_archive', { project: p.id, confirm: true });
  let ok = good(r) && r.body.ok === true && r.body.archived !== false;
  if (ok) moveTo(p, true);
  await loadProjects(true);
  if (!ok && !r.status) ok = list.old.some(x => x.id === p.id);      // 没收到回应，但列表说已经归档了
  arcBusy(false);
  if (!ok) { arcSay(say(r, r.status ? '没归档成，请再试一次' : '没收到回应，不确定归档了没有。请稍后再看看列表')); return; }
  $('arc').close();
  if (doc && doc.id === p.id) { go('home'); side(true); }
  const freed = r.body.removedBytes;
  shelfSay(`已归档《${p.title}》` + (freed > 0 ? `，腾出 ${sizeOf(freed)}` : freed === 0 ? '，没有缓存需要清理' : ''));
  if ($('shelf').checkVisibility()) $('shelf').focus({ preventScroll: true });
}
async function unshelve(p, b) {
  if (b.disabled) return;
  b.disabled = true; b.textContent = '正在恢复…'; shelfSay('');
  const r = await ask('project_restore', { project: p.id });
  let ok = good(r) && r.body.ok === true && r.body.archived !== true;
  if (ok) moveTo(p, false);
  await loadProjects(true);
  if (!ok && !r.status) ok = list.items.some(x => x.id === p.id);
  if (b.isConnected) { b.disabled = false; b.textContent = '恢复'; }
  shelfSay(ok ? `《${p.title}》回到最近工程了。清掉的缓存不会马上重建，用到时再生成` : say(r, r.status ? '没恢复成，请再试一次' : '没收到回应，请再试一次'), !ok);
  if (document.activeElement === document.body && $('side').checkVisibility()) ($('shelf').hidden ? document.querySelector('.srch') : $('shelf')).focus({ preventScroll: true });
}
/** 服务已经答应了就先在页面上挪好；在这之前发出去、晚回来的旧列表不再采用 */
function moveTo(p, old) {
  const same = x => x.id === p.id, at = list.items.find(same) || list.old.find(same) || p;
  const moved = { ...at, archived: old, canArchive: !old, cacheBytes: old ? 0 : at.cacheBytes }, t = x => Date.parse(x.updatedAt) || 0;
  list.items = list.items.filter(x => !same(x)); list.old = list.old.filter(x => !same(x));
  const to = old ? list.old : list.items; to.push(moved); to.sort((a, b) => t(b) - t(a));
  list.took = ++list.turn; redraw();
}
function startShelfEvents() {
  const d = $('arc');
  $('shelf').onclick = () => openShelf(!shelf.on);
  $('arcNo').onclick = () => d.close(); $('arcGo').onclick = shelve;
  d.addEventListener('cancel', e => { if (shelf.busy) e.preventDefault(); });
  // 在弹窗里点按和按 Esc，不算点了左栏外面
  d.addEventListener('pointerdown', e => e.stopPropagation());
  // 正在归档时按钮都锁着，焦点会落到页面上，所以在最外层接 Esc
  addEventListener('keydown', e => { if (e.key === 'Escape' && d.open) { e.stopPropagation(); if (shelf.busy) e.preventDefault(); } }, true);
  d.addEventListener('close', () => { shelf.p = null; });
}
