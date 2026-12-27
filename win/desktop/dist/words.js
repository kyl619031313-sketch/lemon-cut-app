// 设置里的「领域词」：品牌名、行业术语，顿号分隔。Mac 和 Windows 用同一份。只对以后新建的工程生效。
const WORDS_MAX = 500;
const wds = { saved: null, keep: null, turn: 0, busy: false };      // keep：关掉设置时还没保存的内容，再打开还在
/** 换行当顿号，首尾空白去掉 */
const wordsOf = () => $('wText').value.trim().replace(/\s*\n\s*/g, '、');
function wordsSay(text, kind = '') { const n = $('wMsg'); n.setAttribute('role', kind === 'bad' ? 'alert' : 'status'); n.dataset.kind = kind; n.textContent = text; }
const tooLong = n => `现在 ${n} 字，最多 ${WORDS_MAX} 字，请精简一些`;
function countWords() {
  const n = [...wordsOf()].length, over = n > WORDS_MAX;
  $('wNum').textContent = `${n} / ${WORDS_MAX}`; $('wNum').toggleAttribute('data-over', over);
  $('wText').setAttribute('aria-invalid', String(over));
  return n;
}
function buildWords() {
  $('wds').replaceChildren(h('h2', {}, '领域词'), h('p.sub', { id: 'wTip' }, '写上品牌名、行业术语，用顿号隔开。听写和改字提示会参考，只对以后新建的工程生效。'),
    h('textarea', { id: 'wText', rows: 3, spellcheck: false, autocomplete: 'off', 'aria-label': '领域词', 'aria-describedby': 'wTip wNum', placeholder: '比如：品牌名、产品型号、行业术语', oninput: () => { const n = countWords(); wordsSay(n > WORDS_MAX ? tooLong(n) : '', n > WORDS_MAX ? 'bad' : ''); } }),
    h('p', { id: 'wMsg', role: 'status' }),
    h('div.mact', {}, h('span.sub', { id: 'wNum' }), btn('保存领域词', saveWords, '', { id: 'wSave' })));
}
async function loadWords() {
  const turn = ++wds.turn; wds.busy = false;
  $('wds').replaceChildren(h('h2', {}, '领域词'), h('p.sub', { role: 'status' }, '正在读取…'));
  const r = await ask('words_get');
  if (turn !== wds.turn) return;
  if (!good(r) || r.body.ok !== true || typeof r.body.words !== 'string') {
    $('wds').replaceChildren(h('h2', {}, '领域词'), h('div.note', { role: 'alert' }, h('p', {}, say(r, '领域词读不出来，服务没有回应')), btn('重试', loadWords)));
    return;
  }
  wds.saved = r.body.words; buildWords();
  const kept = wds.keep !== null && wds.keep !== wds.saved; $('wText').value = kept ? wds.keep : wds.saved; wds.keep = null;
  const n = countWords(); if (n > WORDS_MAX) wordsSay(tooLong(n), 'bad'); else if (kept) wordsSay('上次改的还没保存');
}
async function saveWords() {
  if (wds.busy) return;
  const words = wordsOf(), n = countWords();
  if (n > WORDS_MAX) { wordsSay(tooLong(n), 'bad'); $('wText').focus(); return; }
  const turn = ++wds.turn, lock = on => { wds.busy = on; $('wText').readOnly = on; $('wSave').disabled = on; $('wSave').textContent = on ? '正在保存…' : '保存领域词'; };
  wordsSay(''); lock(true);
  const r = await ask('words_save', { words }), ok = good(r) && r.body.ok === true;
  if (turn !== wds.turn) { if (ok && wds.keep === words) wds.keep = null; return; }      // 等的时候关掉了设置
  lock(false);
  if (ok) { wds.saved = typeof r.body.words === 'string' ? r.body.words : words; $('wText').value = wds.saved; countWords(); wordsSay(wds.saved ? '已保存，以后新建的工程会用上' : '已清空', 'ok'); }
  else wordsSay(say(r, r.status ? '没存上，请再试一次' : '没收到回应，不确定存上没有。请再保存一次'), 'bad');
  $('wSave').focus({ preventScroll: true });
}
function startWordsEvents() {
  $('set').addEventListener('close', () => {
    if ($('wText') && wordsOf() !== wds.saved) wds.keep = wordsOf();
    wds.turn++; wds.busy = false; $('wds').replaceChildren();
  });
}
