// 设置里的「AI 模型」：选服务、填地址、模型名和密钥，测试连接，保存。Mac 和 Windows 用同一份。
// 密钥只在输入框里：不进页面偏好、不打日志、不报给测试脚本；保存成功、换地址、关掉设置都会清空。
const DEEPSEEK = { baseUrl: 'https://api.deepseek.com', model: 'deepseek-v4-flash' };
const mdl = { s: null, at: 'deepseek', custom: { baseUrl: '', model: '' }, deep: DEEPSEEK.model, turn: 0, busy: '' };
const sameUrl = u => String(u || '').trim().replace(/\/+$/, '');
/** 服务说缺密钥：按代码认，也按提示里的字认（处理失败时只有一句话） */
const needModel = (msg, code) => code === 'AI_NOT_CONFIGURED' || /去模型设置|还没有配置 AI/.test(String(msg || ''));
const modelBtn = (cls = '') => btn('去模型设置', () => openSettings(true), cls, { 'data-model': '' });

/** 地址哪里不对，返回要显示的话；没问题返回 '' */
function urlWrong(text) {
  let u; try { u = new URL(text); } catch { return '地址不对，要以 https:// 开头'; }
  if (u.username || u.password || u.search || u.hash) return '地址里不要带密钥、问号或井号';
  if (u.protocol === 'https:') return '';
  return u.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(u.hostname) ? '' : '地址要以 https:// 开头，免得密钥被别人看到';
}
const mdlUrl = () => mdl.at === 'deepseek' ? DEEPSEEK.baseUrl : sameUrl($('mUrl').value);
/** 存过密钥、地址又没变，才可以留空 */
const keyKept = () => !!(mdl.s && mdl.s.hasKey) && mdlUrl() !== '' && mdlUrl() === sameUrl(mdl.s.baseUrl);
function mdlSay(text, kind = '') {
  const n = $('mMsg'); n.textContent = text; n.dataset.kind = kind; n.setAttribute('role', kind === 'bad' ? 'alert' : 'status');
}
function clearKey() { const k = $('mKey'); if (k) k.value = ''; }
function paintKey() {
  const kept = keyKept();
  $('mKey').placeholder = kept ? '已保存，留空就继续用' : '粘贴你自己的密钥';
  $('mKeyTip').textContent = kept ? '' : mdl.s && mdl.s.hasKey ? '换了地址，密钥要重新填' : '在模型服务的官网可以申请';
}
/** 把表单换成当前选的服务。填了一半的自定义地址切走再切回来还在，密钥不留 */
function paintProvider() {
  const deep = mdl.at === 'deepseek';
  for (const r of document.querySelectorAll('[name=mProvider]')) r.checked = r.value === mdl.at;
  $('mUrl').value = deep ? DEEPSEEK.baseUrl : mdl.custom.baseUrl; $('mUrl').readOnly = deep;
  $('mModel').value = deep ? mdl.deep : mdl.custom.model;
  $('mModel').placeholder = deep ? DEEPSEEK.model : '服务给的模型名';
  paintKey();
}
function setBusy(what) {
  mdl.busy = what; $('mFields').disabled = !!what;
  $('mTest').textContent = what === 'test' ? '正在测试…' : '测试连接'; $('mSave').textContent = what === 'save' ? '正在保存…' : '保存';
}
function buildModel() {
  const edited = () => mdlSay('');
  const pick = (id, text) => h('label', {}, h('input', { type: 'radio', name: 'mProvider', value: id, onchange: () => { mdl.at = id; clearKey(); edited(); paintProvider(); } }), h('span', {}, text));
  const row = (id, text, props, tip) => h('div.mrow', {}, h('label', { for: id }, text), h('input', { id, autocomplete: 'off', spellcheck: false, autocapitalize: 'off', ...props }), tip || null);
  $('mdl').replaceChildren(h('h2', {}, 'AI 模型'), h('p.sub', {}, '剪辑时会把口播文字发给你选的服务，费用由你的账号付。'),
    h('form', { id: 'mForm', noValidate: true, onsubmit: e => { e.preventDefault(); sendModel('save'); } }, h('fieldset', { id: 'mFields' },
      h('div.mseg', { role: 'radiogroup', 'aria-label': '模型服务' }, pick('deepseek', 'DeepSeek'), pick('custom', 'OpenAI 兼容')),
      row('mUrl', '地址', { type: 'text', inputMode: 'url', placeholder: 'https://', oninput: () => {
        // 密钥是给原来那个地址的，不能跟着发到新地址
        const had = !!$('mKey').value; mdl.custom.baseUrl = $('mUrl').value; clearKey(); edited(); paintKey(); if (had) mdlSay('地址改了，密钥要重新填');
      } }),
      row('mModel', '模型名', { type: 'text', oninput: () => { if (mdl.at === 'deepseek') mdl.deep = $('mModel').value; else mdl.custom.model = $('mModel').value; edited(); } }),
      row('mKey', '密钥', { type: 'password', oninput: edited, 'aria-describedby': 'mKeyTip' }, h('span.sub', { id: 'mKeyTip' })),
      h('p', { id: 'mMsg', role: 'status' }),
      h('div.mact', {}, h('span.sub', {}, '测试会真的问一次模型，可能产生少量费用'), btn('测试连接', () => sendModel('test'), '', { id: 'mTest' }), h('button.btn.pri', { type: 'submit', id: 'mSave' }, '保存')))));
}
async function loadModel(toKey) {
  const turn = ++mdl.turn; mdl.busy = '';
  $('mdl').replaceChildren(h('h2', {}, 'AI 模型'), h('p.sub', { role: 'status' }, '正在读取…'));
  const r = await ask('model_get');
  if (turn !== mdl.turn) return;
  if (!good(r) || r.body.ok !== true) {
    $('mdl').replaceChildren(h('h2', {}, 'AI 模型'), h('div.note', { role: 'alert' }, h('p', {}, say(r, '模型设置读不出来，服务没有回应')), btn('重试', () => loadModel(toKey))));
    return;
  }
  takeModel(r.body); buildModel(); setBusy(''); paintProvider();
  if (toKey) $(mdl.at === 'custom' && !mdl.custom.baseUrl ? 'mUrl' : 'mKey').focus();
}
function takeModel(b) {
  mdl.s = { provider: b.provider === 'custom' ? 'custom' : 'deepseek', baseUrl: b.baseUrl || '', model: b.model || '', hasKey: b.hasKey === true };
  mdl.at = mdl.s.provider; mdl.custom = { baseUrl: '', model: '' }; mdl.deep = DEEPSEEK.model;
  if (mdl.at === 'custom') mdl.custom = { baseUrl: mdl.s.baseUrl, model: mdl.s.model }; else mdl.deep = mdl.s.model || DEEPSEEK.model;
}
async function sendModel(what) {
  if (mdl.busy) return;
  const stop = (id, text) => { mdlSay(text, 'bad'); $(id).focus(); };
  const url = mdlUrl(), model = $('mModel').value.trim(), key = $('mKey').value.trim(), kept = keyKept();
  if (mdl.at === 'custom') { const bad = url ? urlWrong(url) : '请填地址'; if (bad) return stop('mUrl', bad); }
  if (!model) return stop('mModel', '请填模型名');
  if (!key && !kept) return stop('mKey', mdl.s.hasKey ? '换了地址，请重新填密钥' : '请填密钥');
  const turn = ++mdl.turn; mdlSay(''); setBusy(what);
  // 地址没变就原样送回存着的写法，免得多一个斜杠被当成换了地址
  const r = await ask(what === 'test' ? 'model_test' : 'model_save', { config: { provider: mdl.at, baseUrl: kept ? mdl.s.baseUrl : url, model, key } });
  const ok = good(r) && r.body.ok === true;
  if (ok && what === 'save') modelSaved();
  if (turn !== mdl.turn) return;      // 等的时候关掉了设置
  setBusy('');
  if (!ok) mdlSay(say(r, r.status ? (what === 'test' ? '没连上，检查一下地址、模型名和密钥' : '没存上，请再试一次') : what === 'test' ? '没收到回应，请再试一次' : '没收到回应，不确定存上没有。关掉设置再打开看看'), 'bad');
  else if (what === 'test') mdlSay((r.body.msg || '连接正常') + (dirtyModel() ? '。还没保存' : ''), 'ok');
  else { clearKey(); takeModel(r.body); paintProvider(); mdlSay(r.body.msg || '已保存', 'ok'); }
  $(what === 'test' ? 'mTest' : 'mSave').focus({ preventScroll: true });
}
const dirtyModel = () => !!$('mKey').value || mdl.at !== mdl.s.provider || mdlUrl() !== sameUrl(mdl.s.baseUrl) || $('mModel').value.trim() !== mdl.s.model;
/** 配好以后，页面上「缺密钥」的提示收起来；没做完的那条由用户自己点「接着做」 */
function modelSaved() {
  if (needModel(neu.msg)) { neu.msg = ''; if (page === 'new') draw(); }
  if (doc && needModel(doc.saymsg)) { doc.saymsg = ''; paintFilm(doc); }
}
function openSettings(toKey) {
  const s = $('set'); if (!s.open) { s.showModal(); loadWords(); }
  loadModel(toKey);
}
function startModelEvents() {
  const s = $('set'); let down = false;
  const outside = e => { const r = s.getBoundingClientRect(); return e.target === s && (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom); };
  $('gear').addEventListener('click', () => openSettings());
  $('setx').onclick = () => s.close();
  // 按下和松开都在框外才算点外面；在输入框里拖选文字滑出去不会关掉
  s.addEventListener('pointerdown', e => { down = outside(e); });
  s.addEventListener('click', e => { if (down && outside(e)) s.close(); });
  const wipe = () => { mdl.turn++; mdl.busy = ''; mdl.s = null; clearKey(); $('mdl').replaceChildren(); };
  s.addEventListener('close', wipe); addEventListener('pagehide', wipe);
}
