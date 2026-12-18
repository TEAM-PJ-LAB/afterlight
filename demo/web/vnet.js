// AFTERLIGHT 가상 네트워크(화면 쪽). 이 화면의 fetch·EventSource·<img src="/api/…">를 부모 창의 가상 네트워크로 보낸다.
// 화면 코드(라즈베리파이에서 쓰는 board·citizen·owner·setup·map.html)는 그대로 두고, 통신과 휴대폰 위치(GPS)만 바꿔 끼운다.
(() => {
  const DEV = window.name || 'unknown';
  const realFetch = window.fetch.bind(window);
  window.__realFetch = realFetch;                       // 자기 파일(도로선 등)은 진짜로 받는다
  let n = 0;
  const wait = new Map(), streams = new Map();
  const post = m => parent.postMessage({al: 1, dev: DEV, ...m}, '*');
  addEventListener('message', e => {
    const m = e.data;
    if (e.source !== parent || !m || !m.al) return;
    if (m.t === 'res') {
      const w = wait.get(m.id); if (!w) return; wait.delete(m.id);
      if (m.err) w.rej(new TypeError('Failed to fetch'));
      else w.res(new Response([101, 204, 205, 304].includes(m.status) ? null : m.body, {status: m.status, headers: m.headers}));
    } else if (m.t === 'sse') streams.get(m.id)?._on(m);
    else if (m.t === 'do') act(m);
    else if (m.t === 'gps') { const w = gw.get(m.id); gw.delete(m.id); if (w) m.err ? w[1]({code: m.err, message: '위치를 가져오지 못함'}) : w[0](m.pos); }
    else if (m.t === 'ls') Object.assign(mem, m.data);
  });
  // 가상 GPS: 휴대폰 위치는 부모(시연 페이지)가 정한다. 실제 브라우저처럼 https(보안 문맥)에서만 준다
  const gw = new Map();
  {
    const geo = {
      getCurrentPosition(ok, no = () => {}) {
        if (!window.isSecureContext) return void setTimeout(() => no({code: 1, message: 'https 아님'}), 0);
        const id = ++n; gw.set(id, [p => ok({coords: {...p, altitude: null, altitudeAccuracy: null, heading: null, speed: null}, timestamp: Date.now()}), no]);
        post({t: 'gps', id});
      },
      watchPosition(ok, no) { this.getCurrentPosition(ok, no); return 1; },
      clearWatch() {},
    };
    try { Object.defineProperty(navigator, 'geolocation', {value: geo, configurable: true}); } catch (e) { /* 그대로 */ }
  }
  // 아티팩트 뷰어처럼 localStorage가 막힌 곳: 부모가 기억해 두는 저장소로 대신한다(사장님 화면 → 설정 화면 가게 코드 자동 채움)
  const mem = {};
  try { localStorage.setItem('__al', '1'); localStorage.removeItem('__al'); }
  catch (e) {
    const ls = {getItem: k => (k in mem ? mem[k] : null), setItem: (k, v) => { mem[k] = String(v); post({t: 'ls-set', k, v: String(v)}); },
                removeItem: k => { delete mem[k]; post({t: 'ls-set', k, v: null}); }, clear() {}, key: () => null, get length() { return Object.keys(mem).length; }};
    try { Object.defineProperty(window, 'localStorage', {value: ls, configurable: true}); } catch (_) { /* 그대로 */ }
  }
  window.fetch = (input, opt = {}) => {
    const url = typeof input === 'string' ? input : input.url;
    if (!url.startsWith('/')) return realFetch(input, opt);
    return new Promise((res, rej) => {
      const id = ++n; wait.set(id, {res, rej});
      post({t: 'req', id, method: (opt.method || 'GET').toUpperCase(), url, headers: [...new Headers(opt.headers || {})],
            body: opt.body == null ? '' : String(opt.body)});
    });
  };
  class VES extends EventTarget {
    constructor(url) { super(); this.url = url; this.readyState = 0; this.onopen = this.onmessage = this.onerror = null; this._open(); }
    _open() { this.id = ++n; this.buf = ''; streams.set(this.id, this); post({t: 'sse-open', id: this.id, url: this.url}); }
    _on(m) {
      if (m.k === 'open') { this.readyState = 1; this._fire(new Event('open')); return; }
      if (m.k === 'data') {
        this.buf += m.text; let i;
        while ((i = this.buf.indexOf('\n\n')) >= 0) {
          const blk = this.buf.slice(0, i); this.buf = this.buf.slice(i + 2);
          const data = blk.split('\n').filter(l => l.startsWith('data:')).map(l => l.slice(5).replace(/^ /, '')).join('\n');
          if (data) this._fire(new MessageEvent('message', {data}));
        }
        return;
      }
      streams.delete(this.id);                           // 끊김: 브라우저 EventSource처럼 3초 뒤 다시 붙는다(retry: 3000)
      if (this.readyState === 2) return;
      this.readyState = 0; this._fire(new Event('error'));
      setTimeout(() => this.readyState !== 2 && this._open(), 3000);
    }
    _fire(e) { this['on' + e.type]?.call(this, e); this.dispatchEvent(e); }
    close() { this.readyState = 2; streams.delete(this.id); post({t: 'sse-close', id: this.id}); }
  }
  window.EventSource = VES;
  const img = el => {
    const s = el.getAttribute('src');
    if (!s || !s.startsWith('/api/') || el.dataset.v === s) return;
    el.dataset.v = s;
    fetch(s).then(r => r.blob()).then(b => { el.src = URL.createObjectURL(b); }).catch(() => {});
  };
  new MutationObserver(ms => { for (const m of ms) for (const x of m.addedNodes) if (x.nodeType === 1) (x.tagName === 'IMG' ? [x] : x.querySelectorAll('img')).forEach(img); })
    .observe(document, {childList: true, subtree: true});
  // 시연 틀은 입력 창(prompt)을 막는다: 운영자 콘솔의 가게 등록·단말 연결은 기본값으로 진행
  window.prompt = (q, d) => d ?? (/테이블 수/.test(q) ? '10' : '');
  // 자동 시연: 부모가 이 화면의 버튼을 누르거나 칸을 채운다(사람이 누르는 것과 같은 코드 경로)
  const css = document.createElement('style');
  css.textContent = '.vtap{outline:4px solid #ffb547!important;outline-offset:3px;transition:outline-color .6s}';
  document.documentElement.appendChild(css);
  function act(m) {
    const all = [...document.querySelectorAll(m.sel)];
    const el = m.text ? all.find(b => b.textContent.includes(m.text)) : all[0];
    const ok = !!el && !el.disabled;             // 누르기 전에 판정(누르면 버튼이 잠시 막혀 실패로 보이고 두 번 눌린다)
    if (ok) {
      // 이 화면 안에서만 스크롤한다(scrollIntoView는 바깥 시연 페이지까지 움직인다). back이면 잠시 뒤 제자리로
      let sc = el.parentElement;
      while (sc && !(/(auto|scroll)/.test(getComputedStyle(sc).overflowY) && sc.scrollHeight > sc.clientHeight)) sc = sc.parentElement;
      sc = sc || document.scrollingElement;
      const top0 = sc.scrollTop, r = el.getBoundingClientRect();
      const box = sc === document.scrollingElement ? {top: 0, height: innerHeight} : sc.getBoundingClientRect();
      if (r.top < box.top || r.bottom > box.top + box.height) {
        sc.scrollTop += r.top - box.top - box.height / 2;
        if (m.back) setTimeout(() => sc.scrollTo({top: top0, behavior: 'smooth'}), 1800);
      }
      el.classList.add('vtap'); setTimeout(() => el.classList.remove('vtap'), 700);
      if (m.value != null) { el.value = m.value; el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); }
      else el.click();
    }
    post({t: 'did', id: m.id, ok});
  }
  post({t: 'hello'});
})();
