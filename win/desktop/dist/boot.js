// 打开软件时的 logo 动效：柠檬被绿点一刀切开，底下出「柠剪」。只放一次，点一下或按键就跳过；后台照常加载。
// 用定时器收尾，不靠动画帧：窗口被挡住时系统会停动画帧，界面不能因此出不来。
const LemonBoot = (() => {
  const root = document.documentElement, box = document.getElementById('boot'), ui = document.getElementById('ui');
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches, EASE = 'cubic-bezier(.2,.7,.2,1)';
  let on = 'boot' in root.dataset, going = false, name, tile, stage;
  if (!on) { box.remove(); return { start() {}, end() {} }; }
  sessionStorage.setItem('booted', '1');     // 只在这次打开期间记着，下次打开软件会重新放
  ui.inert = true;
  const { el, build, intro, rest, T } = Lemon;
  // 底板和构图照 logo.svg，柠檬在上面动
  const svg = el('svg', { viewBox: '0 0 32 32' }, box);
  tile = el('g', {}, svg);
  el('rect', { width: 32, height: 32, rx: 7, fill: '#1D1D1F' }, tile);
  el('rect', { x: .12, y: .12, width: 31.76, height: 31.76, rx: 6.88, fill: 'none', stroke: '#fff', 'stroke-opacity': .14, 'stroke-width': .24 }, tile);
  stage = build(el('g', { transform: 'translate(2.16 2.72) scale(.8) translate(15.9 15.27) scale(.0416667)' }, svg));
  name = document.createElement('b'); name.textContent = '柠剪'; box.append(name);
  tile.style.opacity = name.style.opacity = 0;
  stage.draw(calm ? { ...rest(), op: 0 } : intro(0));
  /** 画第 t 秒的样子 */
  const frame = t => {
    stage.draw(intro(t));
    const a = Lemon.out(Lemon.pr(t, 0, .22)), b = Lemon.out(Lemon.pr(t, .82, 1.2)), s = .9 + .1 * a;
    tile.style.opacity = a; tile.setAttribute('transform', `translate(${16 - 16 * s} ${16 - 16 * s}) scale(${s})`);
    name.style.opacity = b; name.style.transform = `translateY(${(1 - b) * 8}px)`;
  };
  function start() {
    if (!on || going) return;
    going = true;
    if (calm) {
      stage.draw(rest()); tile.style.opacity = name.style.opacity = 1;
      box.animate([{ opacity: 0 }, { opacity: 1 }], 300); setTimeout(end, 1000); return;
    }
    const t0 = performance.now(), tick = () => { if (!on) return; frame(Math.min(T.intro + .4, (performance.now() - t0) / 1000)); requestAnimationFrame(tick); };
    requestAnimationFrame(tick);
    setTimeout(end, T.intro * 1000);
  }
  function end(now) {
    if (!on || box.dataset.out) return;
    const done = () => { on = false; box.remove(); };
    ui.inert = false;
    removeEventListener('keydown', key, true);
    if (now === true) { delete root.dataset.boot; return done(); }
    box.dataset.out = '1'; box.style.pointerEvents = 'none';
    delete root.dataset.boot;
    box.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: calm ? 'none' : 'scale(1.06)' }], { duration: 260, easing: 'ease-in', fill: 'forwards' });
    const show = (e, delay, dy) => e && e.animate([{ opacity: 0, transform: calm || !dy ? 'none' : `translateY(${dy}px)` }, { opacity: 1, transform: 'none' }], { duration: 420, delay, easing: EASE, fill: 'backwards' });
    show(ui.querySelector('.tb'), 120, 0); show(ui.querySelector('main'), 120, 0);   // 只淡入不位移：后面的系统玻璃不会跟着动
    if (!calm) ui.querySelectorAll('.bars i').forEach((b, i) => b.animate([{ transform: 'scaleY(.1)' }, { transform: 'none' }], { duration: 520, delay: 160 + i * 5, easing: EASE, fill: 'backwards' }));
    setTimeout(done, 280);
  }
  const key = e => { if (e.metaKey || e.ctrlKey) return; e.preventDefault(); e.stopPropagation(); end(); };
  addEventListener('keydown', key, true);
  box.addEventListener('pointerdown', () => end());
  setTimeout(start, 3000);                    // 首帧一直没报上来也要放完，不能卡在这里
  return { start: () => start(), end, frame };
})();
