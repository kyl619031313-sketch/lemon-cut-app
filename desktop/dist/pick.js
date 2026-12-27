// 系统选文件窗口。三种环境分开说：桌面版能用 / 桌面版缺组件 / 普通浏览器。
(function (root) {
  const inDesktop = () => !!(root.__TAURI__ || root.__TAURI_INTERNALS__);
  const opener = () => root.__TAURI__ && root.__TAURI__.dialog && root.__TAURI__.dialog.open;
  const support = () => opener() ? 'ok' : inDesktop() ? 'missing' : 'browser';
  const why = () => ({ ok: '', missing: '这个桌面版缺少选文件组件，请更新柠剪后再试', browser: '请在桌面版里选文件' }[support()]);
  // 返回 { path } / { cancelled } / { error }
  async function pickFile({ title, name, extensions = [] }) {
    if (support() !== 'ok') return { error: why() };
    try {
      let p = await opener()({ multiple: false, directory: false, title, filters: extensions.length ? [{ name, extensions }] : [] });
      if (Array.isArray(p)) p = p[0];
      return p ? { path: p } : { cancelled: true };
    } catch (e) {
      const m = String((e && e.message) || e || '');
      return { error: '打不开选文件窗口' + (/permi|not allowed|denied|forbidden/i.test(m) ? '（没有选文件权限）' : /plugin|not found|undefined/i.test(m) ? '（缺少选文件组件）' : '') };
    }
  }
  root.LemonPick = { support, why, pickFile };
})(typeof window === 'undefined' ? globalThis : window);
