// 文稿改字的草稿保存。规则见《柠剪v2-外壳与草稿接口-v1》：
// 停止输入 1 秒后保存；切页、失焦、退出时立即保存；同一工程只有一个在途写入，期间的修改合并成下一次；
// 只有最后一版收到成功才算「已保存」；409 保留输入、重读比较，不自动覆盖；没拿到回应先 GET 再判断。
(function (root) {
  const IDLE_MS = 1000, RETRY_MS = [1000, 2000, 5000];
  const norm = edits => JSON.stringify(edits.map(e => e.action === 'keep' ? [e.segmentId, 'keep'] : [e.segmentId, 'replace', e.text])
    .sort((a, b) => a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  const toMap = edits => new Map(edits.map(e => [e.segmentId, e]));

  // transport: { get(project), put(project, baseRev, draft) } → { status, body }
  class DraftStore {
    constructor(project, transport, onChange = () => {}, timers = root) {
      Object.assign(this, { project, transport, onChange, timers });
      this.state = 'loading';     // loading | saved | dirty | saving | conflict | error | locked
      this.msg = '';
      this.rev = 0; this.savedAt = null;
      this.confirmed = new Map(); // 服务确认过的版本
      this.edits = new Map();     // 用户眼前的版本
      this.remote = null;         // 冲突时服务上的版本，等用户选
      this.timer = null; this.inflight = null; this.loading = null; this.retries = 0; this.closed = false;
    }
    set(state, msg = '') { this.state = state; this.msg = msg; this.onChange(this); }
    get(id) { return this.edits.get(id) || null; }
    get ready() { return this.state !== 'loading' && this.state !== 'locked'; }
    get blanks() { return [...this.edits.values()].filter(e => e.action === 'replace' && !e.text.trim()).map(e => e.segmentId); }
    // 要发出去的快照：清空了还没写新字的句子先沿用上次存好的内容，不拿空白去覆盖
    snapshot() {
      const out = [];
      for (const e of this.edits.values()) {
        const v = e.action === 'replace' && !e.text.trim() ? this.confirmed.get(e.segmentId) : e;
        if (v) out.push(v.action === 'keep' ? { segmentId: v.segmentId, action: 'keep' } : { segmentId: v.segmentId, action: 'replace', text: v.text });
      }
      return out;
    }
    get dirty() { return norm(this.snapshot()) !== norm([...this.confirmed.values()]); }
    /** 还有没存上的内容（含冲突、清空未填、在途） */
    get unsaved() { return this.ready && (this.dirty || !!this.inflight || this.state === 'conflict' || this.blanks.length > 0); }

    adopt(body) {
      this.rev = body.rev; this.savedAt = body.savedAt; this.confirmed = toMap(body.draft.edits);
    }
    /** 同时只读一次：读两遍的话，后到的那份会盖掉用户刚打的字 */
    load() { return this.loading || (this.loading = this.loadOnce().finally(() => { this.loading = null; })); }
    async loadOnce() {
      const r = await this.transport.get(this.project);
      if (this.closed) return;
      if (r.status === 200) { this.adopt(r.body); this.edits = new Map(this.confirmed); this.set('saved'); return; }
      // 读不到绝不当成空草稿：锁住编辑，服务恢复或用户重试后再读
      this.set('locked', r.body.msg || '读不到草稿');
    }
    replace(id, text) { return this.change(id, { segmentId: id, action: 'replace', text }); }
    keep(id) { return this.change(id, { segmentId: id, action: 'keep' }); }
    clear(id) { return this.change(id, null); }
    change(id, edit) {
      if (!this.ready) return false;
      if (edit) this.edits.set(id, edit); else this.edits.delete(id);
      if (this.state === 'conflict') { this.onChange(this); return true; }   // 冲突没选之前只留在页面上
      this.retries = 0;
      if (!this.inflight) this.settle();
      if (this.dirty || this.inflight) this.schedule(IDLE_MS);
      return true;
    }
    schedule(ms) {
      this.timers.clearTimeout(this.timer);
      this.timer = this.timers.setTimeout(() => { this.timer = null; this.save(); }, ms);
    }
    /** 不在写的时候，按内容给出真实状态 */
    settle() {
      if (this.dirty) this.set('dirty');
      else if (this.blanks.length) this.set('dirty', '有一句清空了，写上字或选「保留原文」才会保存');
      else this.set('saved');
    }
    /** 立即保存，直到没有新修改或停下来等人。切页、失焦、退出都调它。返回是否全部存好。 */
    async flush() {
      this.timers.clearTimeout(this.timer); this.timer = null;
      while (this.inflight) await this.inflight;
      this.timers.clearTimeout(this.timer); this.timer = null;
      if (this.ready && this.state !== 'conflict' && this.dirty) await this.save();
      return !this.unsaved;
    }
    save() {
      if (this.inflight) return this.inflight.then(() => this.save());
      if (this.closed || !this.ready || this.state === 'conflict') return Promise.resolve();
      if (!this.dirty) { this.settle(); return Promise.resolve(); }
      this.inflight = this.putOnce().finally(() => { this.inflight = null; }).then(() => {
        if (this.closed || this.state !== 'saving') return;   // 冲突或出错：停下，不接着写
        this.settle();
        if (this.dirty && !this.timer) this.schedule(IDLE_MS);  // 写的时候又改了
      });
      return this.inflight;
    }
    async putOnce() {
      const sent = this.snapshot(), base = this.rev;
      this.set('saving');
      const r = await this.transport.put(this.project, base, { edits: sent });
      if (r.status === 200) { this.adopt(r.body); this.retries = 0; return; }
      const code = r.body.code;
      // 409：别处改过；没回应 / 写入结果不明：都先读回来比较
      if (r.status === 409 || r.status === 0 || code === 'WRITE_FAILED') return this.reconcile(sent, base, r);
      if (code === 'STOPPING') return this.fail(r, true);
      this.fail(r, false);
    }
    async reconcile(sent, base, r) {
      const g = await this.transport.get(this.project);
      if (g.status !== 200) return this.fail(r.status === 409 ? g : r, true);
      const same = norm(g.body.draft.edits) === norm(sent);
      if (same) { this.adopt(g.body); this.retries = 0; return; }        // 其实已经存上了
      if (g.body.rev === base) return this.fail(r, true);                 // 确认没写进去，可以安全重试
      if (norm(g.body.draft.edits) === norm([...this.confirmed.values()])) {   // 版本号变了、内容没变：没有东西会被盖掉
        this.adopt(g.body); return;
      }
      this.remote = g.body;
      this.set('conflict', '这份草稿在别处改过。你的修改还在，请选留哪一份');
    }
    fail(r, retry) {
      this.set('error', (r.body && r.body.msg) || '没存上');
      if (retry && this.retries < RETRY_MS.length && !this.timer) this.schedule(RETRY_MS[this.retries++]);
    }
    /** 用户选了：'mine' 用我改的（盖掉别处的），'theirs' 用别处的 */
    resolve(which) {
      if (this.state !== 'conflict') return Promise.resolve();
      this.adopt(this.remote); this.remote = null;
      if (which === 'theirs') { this.edits = new Map(this.confirmed); this.set('saved'); return Promise.resolve(); }
      this.set('dirty');
      return this.save();
    }
    /** 服务（重新）就绪时调用 */
    resume() {
      if (!this.ready) return this.load();
      if (this.state === 'error') { this.retries = 0; return this.flush(); }
      return Promise.resolve();
    }
    close() { this.closed = true; this.timers.clearTimeout(this.timer); }
  }
  const label = s => ({ loading: '正在读取草稿…', saving: '正在保存…', saved: s.savedAt ? '已保存' : '还没有修改',
    dirty: s.msg || '还没保存', conflict: s.msg, error: '没存上：' + s.msg + '。你的修改还在页面上', locked: '草稿读不出来：' + s.msg }[s.state]);
  root.LemonDraft = { DraftStore, label, IDLE_MS };
})(typeof window === 'undefined' ? globalThis : window);
